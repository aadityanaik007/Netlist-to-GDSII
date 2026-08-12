"""Experiment orchestration: run the same design under many PD configurations.

Responsibilities:

* expand the parameter matrix into isolated runs (one ``FLOW_VARIANT`` each)
* generate each run's ORFS config file
* invoke the flow, capturing stdout and stderr to disk
* record success/failure, total runtime, and per-stage runtimes
* never overwrite a previous experiment's results
* support resuming only the failed or missing experiments

The bookkeeping lives in ``results/analysis/runs/<experiment_id>/status.json``,
which is what makes resume possible across separate invocations of the tool.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import shutil
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Iterable, Sequence

from .config import FlowConfig
from .experiments import Experiment, ExperimentMatrix, write_config_mk
from .orfs import InvocationResult, OrfsInvoker, format_command
from .parsers import parse_stage_trailer, summarise_runtimes
from .paths import run_record_dir, variant_paths
from .sdc import write_experiment_sdc

logger = logging.getLogger(__name__)


class RunStatus(str, Enum):
    """Terminal state of one experiment."""

    SUCCESS = "success"
    FAILED = "failed"
    TIMEOUT = "timeout"
    SKIPPED = "skipped"
    NOT_RUN = "not_run"

    @property
    def is_rerunnable(self) -> bool:
        return self in {RunStatus.FAILED, RunStatus.TIMEOUT, RunStatus.NOT_RUN}


@dataclass
class RunRecord:
    """Persistent record of one experiment run."""

    experiment_id: str
    variables: dict[str, str] = field(default_factory=dict)
    status: str = RunStatus.NOT_RUN.value
    returncode: int | None = None
    duration_s: float | None = None
    started_at: str | None = None
    finished_at: str | None = None
    command: str | None = None
    config_path: str | None = None
    stdout_path: str | None = None
    stderr_path: str | None = None
    stage_runtimes_s: dict[str, float] = field(default_factory=dict)
    runtime_summary: dict[str, float] = field(default_factory=dict)
    reached_gdsii: bool = False
    error_tail: str | None = None

    @property
    def succeeded(self) -> bool:
        return self.status == RunStatus.SUCCESS.value

    def to_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    @classmethod
    def from_json(cls, path: Path) -> RunRecord | None:
        """Load a record, returning ``None`` if it is absent or corrupt.

        A corrupt record is treated as "never ran" rather than an error: the
        worst case is that we redo one experiment, which is strictly safer than
        refusing to proceed.
        """
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("ignoring unreadable run record %s: %s", path, exc)
            return None
        if not isinstance(data, dict) or "experiment_id" not in data:
            logger.warning("ignoring malformed run record %s", path)
            return None
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


class ExperimentRunner:
    """Drives a whole experiment matrix through ORFS."""

    def __init__(self, config: FlowConfig, invoker: OrfsInvoker | None = None) -> None:
        self._config = config
        self._invoker = invoker or OrfsInvoker(config)

    # -- planning -------------------------------------------------------------

    def load_record(self, experiment_id: str) -> RunRecord | None:
        path = run_record_dir(self._config, experiment_id) / "status.json"
        return RunRecord.from_json(path) if path.is_file() else None

    def plan(
        self,
        experiments: Sequence[Experiment],
        rerun_failed: bool = False,
        force: bool = False,
    ) -> tuple[list[Experiment], list[Experiment]]:
        """Split experiments into (to_run, to_skip).

        Default policy is "run only what has no record yet", which makes repeated
        invocations cheap and guarantees a completed experiment is never
        clobbered. ``rerun_failed`` additionally retries failures and timeouts;
        ``force`` reruns everything.
        """
        to_run: list[Experiment] = []
        to_skip: list[Experiment] = []

        for experiment in experiments:
            if force:
                to_run.append(experiment)
                continue
            record = self.load_record(experiment.exp_id)
            if record is None:
                to_run.append(experiment)
                continue
            if record.succeeded:
                to_skip.append(experiment)
                continue
            if rerun_failed:
                to_run.append(experiment)
            else:
                to_skip.append(experiment)

        return to_run, to_skip

    # -- execution ------------------------------------------------------------

    def _collect_stage_runtimes(self, experiment_id: str) -> tuple[dict[str, float], dict[str, float]]:
        """Read per-stage ``Elapsed time`` trailers written by OpenROAD."""
        paths = variant_paths(self._config, experiment_id)
        runtimes = []
        for log_path in paths.stage_logs():
            try:
                text = log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            runtime = parse_stage_trailer(log_path.stem, text)
            if runtime is not None:
                runtimes.append(runtime)
        per_stage = {r.stage: round(r.elapsed_s, 3) for r in runtimes}
        return per_stage, summarise_runtimes(runtimes)

    def _clean_variant(self, experiment_id: str) -> None:
        """Delete this experiment's ORFS output before (re)running it.

        ORFS drives the flow with Make, so it is *incremental*: if the stage
        outputs already exist and look newer than their prerequisites, make skips
        them. That is exactly wrong for us. Changing a parameter inside the
        generated config does not necessarily invalidate every downstream target,
        so a rerun could silently keep stale results while reporting success --
        and the measured runtime would be a few seconds of make overhead rather
        than a real flow.

        Deleting the variant's directories forces a genuine full run, which is
        the only thing that makes cross-experiment runtime and QoR comparisons
        meaningful. Only ever called for an experiment the caller has already
        decided to run.
        """
        paths = variant_paths(self._config, experiment_id)
        for directory in (paths.results, paths.logs, paths.reports, paths.objects):
            if directory.is_dir():
                shutil.rmtree(directory, ignore_errors=True)
                logger.debug("cleaned %s", directory)

    def resolve_derived_parameters(
        self, experiment: Experiment, write_files: bool = True
    ) -> dict[str, str]:
        """Turn derived parameters into generated files plus the ORFS variables
        that reference them.

        Currently just the target clock period, which lives in the design's SDC
        rather than in a Makefile. The generated .sdc is written under the
        already-mounted generated-configs directory so the container can see it
        without another bind mount.

        ``write_files=False`` computes the variables without touching the disk,
        so ``--dry-run`` can show the *same* config a real run would use without
        producing side effects.
        """
        config = self._config
        extra: dict[str, str] = {}

        period = experiment.clock_period_ns()
        if period is None:
            return extra

        sdc_dir = config.paths.generated_configs / "sdc"
        filename = f"{experiment.exp_id}.sdc"
        if write_files:
            path = write_experiment_sdc(
                config=config,
                experiment_id=experiment.exp_id,
                period_ns=period,
                output_dir=sdc_dir,
            )
            filename = path.name

        if config.execution.mode == "docker":
            # configs/generated is bind-mounted at /configs (see orfs.py).
            extra["SDC_FILE"] = f"/configs/sdc/{filename}"
        else:
            extra["SDC_FILE"] = str(sdc_dir / filename)

        if write_files:
            logger.info(
                "%s: target clock period %g ns -> %s",
                experiment.exp_id, period, extra["SDC_FILE"],
            )
        return extra

    def run_one(self, experiment: Experiment) -> RunRecord:
        """Generate the config, run the flow, and persist the outcome."""
        config = self._config
        record_dir = run_record_dir(config, experiment.exp_id)
        record_dir.mkdir(parents=True, exist_ok=True)

        self._clean_variant(experiment.exp_id)

        extra_variables = self.resolve_derived_parameters(experiment)

        config_path = write_config_mk(
            experiment=experiment,
            design=config.design,
            output_dir=config.paths.generated_configs,
            common_variables=config.flow.common_variables,
            extra_variables=extra_variables,
        )

        record = RunRecord(
            experiment_id=experiment.exp_id,
            variables=dict(experiment.variables),
            config_path=str(config_path),
            started_at=_now(),
        )

        # Every override is ALSO passed on the make command line, not just written
        # into the generated config.mk.
        #
        # Reason: ORFS includes DESIGN_CONFIG at Makefile:89 but includes the
        # *platform* config later, from scripts/variables.mk:40. Platform configs
        # assign unconditionally (`export MAX_ROUTING_LAYER = metal10`), so they
        # clobber anything a design config set -- no placement inside config.mk
        # can win. GNU Make gives command-line variables the highest precedence
        # of all, so this is the only assignment that reliably survives.
        #
        # config.mk remains the human-readable record of the experiment and still
        # works standalone; the command line just guarantees precedence.
        command_line_variables = {
            **config.flow.common_variables,
            **experiment.orfs_variables(),
            **extra_variables,
        }

        logger.info("running %s  [%s]", experiment.exp_id, experiment.describe())
        result: InvocationResult = self._invoker.run(
            design_config_path=config_path,
            flow_variant=experiment.exp_id,
            stdout_path=record_dir / "stdout.log",
            stderr_path=record_dir / "stderr.log",
            extra_variables=command_line_variables,
        )

        record.finished_at = _now()
        record.duration_s = round(result.duration_s, 3)
        record.returncode = result.returncode
        record.command = format_command(result.command)
        record.stdout_path = str(result.stdout_path)
        record.stderr_path = str(result.stderr_path)

        paths = variant_paths(config, experiment.exp_id)
        record.reached_gdsii = paths.flow_completed()
        record.stage_runtimes_s, record.runtime_summary = self._collect_stage_runtimes(
            experiment.exp_id
        )

        if result.timed_out:
            record.status = RunStatus.TIMEOUT.value
            record.error_tail = f"timed out after {config.flow.timeout_seconds}s"
            logger.error("%s TIMED OUT after %.0fs", experiment.exp_id, result.duration_s)
        elif result.succeeded and record.reached_gdsii:
            record.status = RunStatus.SUCCESS.value
            logger.info(
                "%s OK in %.1fs (routing %.1fs, placement %.1fs)",
                experiment.exp_id,
                result.duration_s,
                record.runtime_summary.get("runtime_routing_s", 0.0),
                record.runtime_summary.get("runtime_placement_s", 0.0),
            )
        else:
            record.status = RunStatus.FAILED.value
            # ORFS writes its errors to stdout, so check there first.
            tail = result.tail(result.stdout_path) or result.tail(result.stderr_path)
            record.error_tail = tail
            logger.error(
                "%s FAILED (rc=%s) after %.1fs\n--- last output ---\n%s",
                experiment.exp_id,
                result.returncode,
                result.duration_s,
                tail,
            )

        record.to_json(record_dir / "status.json")
        return record

    def run_all(
        self,
        matrix: ExperimentMatrix,
        only: Iterable[str] | None = None,
        rerun_failed: bool = False,
        force: bool = False,
        keep_going: bool = True,
    ) -> list[RunRecord]:
        """Run the selected experiments and return every record (run or skipped).

        ``keep_going`` mirrors ``make -k``: one failing configuration should not
        abandon the sweep, because a failure at high utilization is itself a
        result worth recording.
        """
        self._invoker.preflight()

        selected = matrix.select(only)
        to_run, to_skip = self.plan(selected, rerun_failed=rerun_failed, force=force)

        logger.info(
            "%d experiment(s) selected: %d to run, %d already done/skipped",
            len(selected),
            len(to_run),
            len(to_skip),
        )

        records: list[RunRecord] = []
        for experiment in to_skip:
            existing = self.load_record(experiment.exp_id)
            if existing is not None:
                records.append(existing)
                logger.info("skipping %s (status=%s)", experiment.exp_id, existing.status)
            else:
                records.append(
                    RunRecord(
                        experiment_id=experiment.exp_id,
                        variables=dict(experiment.variables),
                        status=RunStatus.SKIPPED.value,
                    )
                )

        for index, experiment in enumerate(to_run, start=1):
            logger.info("[%d/%d] %s", index, len(to_run), experiment.exp_id)
            try:
                record = self.run_one(experiment)
            except Exception as exc:  # noqa: BLE001 - one bad run must not kill the sweep
                logger.exception("unexpected error running %s", experiment.exp_id)
                record = RunRecord(
                    experiment_id=experiment.exp_id,
                    variables=dict(experiment.variables),
                    status=RunStatus.FAILED.value,
                    error_tail=f"{type(exc).__name__}: {exc}",
                    finished_at=_now(),
                )
                record.to_json(run_record_dir(self._config, experiment.exp_id) / "status.json")
            records.append(record)
            if not record.succeeded and not keep_going:
                logger.error("stopping sweep after failure of %s", experiment.exp_id)
                break

        # Preserve the matrix's declaration order in the returned list.
        order = {e.exp_id: i for i, e in enumerate(selected)}
        records.sort(key=lambda r: order.get(r.experiment_id, len(order)))

        succeeded = sum(1 for r in records if r.succeeded)
        logger.info("sweep complete: %d/%d succeeded", succeeded, len(records))
        return records
