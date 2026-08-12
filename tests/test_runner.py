"""Integration tests for the orchestration layer.

These exercise the real ExperimentRunner -- planning, config generation, status
persistence, resume logic and failure handling -- against a stub invoker that
fabricates ORFS-shaped output instead of running OpenROAD. A full sweep takes
~8 minutes of real tool time; these run in milliseconds and still cover the
orchestration code paths that matter.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import write_variant_logs
from pdflow.experiments import ExperimentMatrix
from pdflow.orfs import InvocationResult, OrfsInvoker
from pdflow.runner import ExperimentRunner, RunRecord, RunStatus


class StubInvoker:
    """Stands in for OrfsInvoker: records calls, fabricates outputs."""

    def __init__(self, config, *, outcome: str = "success") -> None:
        self._config = config
        self.outcome = outcome
        self.calls: list[str] = []
        self.command_line_variables: dict[str, dict[str, str]] = {}
        self.preflight_calls = 0

    def preflight(self) -> None:
        self.preflight_calls += 1

    def run(self, design_config_path, flow_variant, stdout_path, stderr_path,
            extra_variables=None, **_):
        self.calls.append(flow_variant)
        self.command_line_variables[flow_variant] = dict(extra_variables or {})
        stdout_path.parent.mkdir(parents=True, exist_ok=True)
        stdout_path.write_text(f"fake ORFS run for {flow_variant}\n", encoding="utf-8")
        stderr_path.write_text("", encoding="utf-8")

        if self.outcome == "success":
            write_variant_logs(self._config.paths.work_home, flow_variant)
            returncode, timed_out = 0, False
        elif self.outcome == "timeout":
            returncode, timed_out = -1, True
        else:
            stdout_path.write_text("ERROR: placement failed\n", encoding="utf-8")
            returncode, timed_out = 2, False

        return InvocationResult(
            command=("stub", flow_variant),
            returncode=returncode,
            duration_s=1.25,
            timed_out=timed_out,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
        )


def _matrix() -> ExperimentMatrix:
    return ExperimentMatrix.from_dict(
        {"sweep": {"axes": {"CORE_UTILIZATION": [50, 60]}}}
    )


# --- happy path ------------------------------------------------------------


def test_runs_every_experiment_and_records_success(flow_config) -> None:
    stub = StubInvoker(flow_config)
    runner = ExperimentRunner(flow_config, invoker=stub)

    records = runner.run_all(_matrix())

    assert stub.preflight_calls == 1
    assert stub.calls == ["util50", "util60"]
    assert all(r.succeeded for r in records)
    assert all(r.reached_gdsii for r in records)


def test_each_experiment_gets_its_own_generated_config(flow_config) -> None:
    runner = ExperimentRunner(flow_config, invoker=StubInvoker(flow_config))
    runner.run_all(_matrix())

    generated = sorted(p.name for p in flow_config.paths.generated_configs.glob("*.mk"))
    assert generated == ["util50.mk", "util60.mk"]
    assert "export CORE_UTILIZATION = 50" in (
        flow_config.paths.generated_configs / "util50.mk"
    ).read_text(encoding="utf-8")


def test_overrides_are_also_passed_on_the_make_command_line(flow_config) -> None:
    """Guards the bug where a platform config silently clobbered an override.

    ORFS includes DESIGN_CONFIG early but the platform config late, and platform
    configs assign unconditionally -- so an override living only in config.mk is
    ignored. GNU Make gives command-line variables the highest precedence, so
    they must be passed there too.
    """
    stub = StubInvoker(flow_config)
    ExperimentRunner(flow_config, invoker=stub).run_all(_matrix())

    passed = stub.command_line_variables["util50"]
    assert passed["CORE_UTILIZATION"] == "50"
    # Common variables ride along too, for the same precedence reason.
    assert passed["LEC_CHECK"] == "0"


def test_command_line_variables_include_derived_ones(flow_config) -> None:
    from pdflow.experiments import Experiment

    cache = flow_config.paths.generated_configs / "sdc"
    cache.mkdir(parents=True)
    (cache / f"_base_{flow_config.design.platform}_{flow_config.design.name}.sdc").write_text(
        "set clk_period 0.46\n", encoding="utf-8"
    )

    stub = StubInvoker(flow_config)
    runner = ExperimentRunner(flow_config, invoker=stub)
    runner.run_one(Experiment("clk0p35", {"CLOCK_PERIOD_NS": "0.35"}))

    passed = stub.command_line_variables["clk0p35"]
    assert passed["SDC_FILE"] == "/configs/sdc/clk0p35.sdc"
    # The derived parameter itself is not an ORFS variable and must not leak.
    assert "CLOCK_PERIOD_NS" not in passed


def test_status_json_is_persisted_with_runtimes(flow_config) -> None:
    runner = ExperimentRunner(flow_config, invoker=StubInvoker(flow_config))
    runner.run_all(_matrix())

    record = runner.load_record("util50")
    assert record is not None
    assert record.status == RunStatus.SUCCESS.value
    assert record.duration_s == pytest.approx(1.25)
    assert record.config_path is not None
    # Per-stage runtimes are read back out of the (fabricated) ORFS logs.
    assert record.stage_runtimes_s["5_2_route"] == pytest.approx(32.15)
    assert record.runtime_summary["runtime_routing_s"] > 0


def test_results_land_in_separate_directories(flow_config) -> None:
    runner = ExperimentRunner(flow_config, invoker=StubInvoker(flow_config))
    runner.run_all(_matrix())

    base = flow_config.paths.work_home / "results" / "nangate45" / "gcd"
    assert (base / "util50" / "6_final.gds").is_file()
    assert (base / "util60" / "6_final.gds").is_file()


# --- resume / skip ---------------------------------------------------------


def test_completed_experiments_are_skipped_on_a_second_run(flow_config) -> None:
    first = StubInvoker(flow_config)
    ExperimentRunner(flow_config, invoker=first).run_all(_matrix())
    assert len(first.calls) == 2

    second = StubInvoker(flow_config)
    records = ExperimentRunner(flow_config, invoker=second).run_all(_matrix())
    assert second.calls == []                     # nothing re-run
    assert all(r.succeeded for r in records)      # previous records returned


def test_force_reruns_everything(flow_config) -> None:
    ExperimentRunner(flow_config, invoker=StubInvoker(flow_config)).run_all(_matrix())
    stub = StubInvoker(flow_config)
    ExperimentRunner(flow_config, invoker=stub).run_all(_matrix(), force=True)
    assert stub.calls == ["util50", "util60"]


def test_rerun_failed_retries_only_the_failures(flow_config) -> None:
    matrix = _matrix()
    # util50 succeeds, util60 fails.
    ok = StubInvoker(flow_config)
    ExperimentRunner(flow_config, invoker=ok).run_all(matrix, only=["util50"])
    bad = StubInvoker(flow_config, outcome="failed")
    ExperimentRunner(flow_config, invoker=bad).run_all(matrix, only=["util60"])

    retry = StubInvoker(flow_config)
    ExperimentRunner(flow_config, invoker=retry).run_all(matrix, rerun_failed=True)
    assert retry.calls == ["util60"]


def test_failed_runs_are_not_retried_by_default(flow_config) -> None:
    ExperimentRunner(flow_config, invoker=StubInvoker(flow_config, outcome="failed")).run_all(
        _matrix()
    )
    stub = StubInvoker(flow_config)
    ExperimentRunner(flow_config, invoker=stub).run_all(_matrix())
    assert stub.calls == []


def test_a_rerun_cleans_stale_output_first(flow_config) -> None:
    """Guards the bug where Make skipped everything and reported a 3s success."""
    runner = ExperimentRunner(flow_config, invoker=StubInvoker(flow_config))
    runner.run_all(_matrix())

    results = flow_config.paths.work_home / "results" / "nangate45" / "gcd" / "util50"
    stale = results / "stale_artifact.txt"
    stale.write_text("left over from a previous parameter set", encoding="utf-8")

    runner.run_all(_matrix(), only=["util50"], force=True)
    assert not stale.exists()
    assert (results / "6_final.gds").is_file()  # and the real output came back


# --- failure handling ------------------------------------------------------


def test_failure_is_recorded_with_the_error_tail(flow_config) -> None:
    runner = ExperimentRunner(flow_config, invoker=StubInvoker(flow_config, outcome="failed"))
    records = runner.run_all(_matrix())

    assert all(r.status == RunStatus.FAILED.value for r in records)
    assert all(not r.reached_gdsii for r in records)
    assert "placement failed" in (records[0].error_tail or "")


def test_timeout_is_distinguished_from_failure(flow_config) -> None:
    runner = ExperimentRunner(flow_config, invoker=StubInvoker(flow_config, outcome="timeout"))
    records = runner.run_all(_matrix())
    assert all(r.status == RunStatus.TIMEOUT.value for r in records)


def test_sweep_continues_past_a_failure_by_default(flow_config) -> None:
    stub = StubInvoker(flow_config, outcome="failed")
    ExperimentRunner(flow_config, invoker=stub).run_all(_matrix())
    assert len(stub.calls) == 2  # both attempted


def test_stop_on_failure_aborts_the_sweep(flow_config) -> None:
    stub = StubInvoker(flow_config, outcome="failed")
    ExperimentRunner(flow_config, invoker=stub).run_all(_matrix(), keep_going=False)
    assert len(stub.calls) == 1


def test_an_exception_in_one_run_does_not_kill_the_sweep(flow_config) -> None:
    class ExplodingInvoker(StubInvoker):
        def run(self, *args, **kwargs):
            if not self.calls:
                self.calls.append("boom")
                raise RuntimeError("docker daemon vanished")
            return super().run(*args, **kwargs)

    runner = ExperimentRunner(flow_config, invoker=ExplodingInvoker(flow_config))
    records = runner.run_all(_matrix())
    assert len(records) == 2
    assert records[0].status == RunStatus.FAILED.value
    assert "docker daemon vanished" in (records[0].error_tail or "")


# --- record robustness -----------------------------------------------------


def test_corrupt_status_json_is_treated_as_never_run(flow_config, tmp_path) -> None:
    runner = ExperimentRunner(flow_config, invoker=StubInvoker(flow_config))
    record_dir = flow_config.paths.analysis_dir / "runs" / "util50"
    record_dir.mkdir(parents=True)
    (record_dir / "status.json").write_text("{not json", encoding="utf-8")

    assert runner.load_record("util50") is None

    stub = StubInvoker(flow_config)
    ExperimentRunner(flow_config, invoker=stub).run_all(_matrix())
    assert "util50" in stub.calls  # re-run rather than trusted


def test_status_json_with_unknown_fields_still_loads(tmp_path: Path) -> None:
    path = tmp_path / "status.json"
    path.write_text(
        '{"experiment_id": "x", "status": "success", "from_a_future_version": 1}',
        encoding="utf-8",
    )
    record = RunRecord.from_json(path)
    assert record is not None
    assert record.experiment_id == "x"
    assert record.succeeded


# --- command construction --------------------------------------------------


def test_docker_command_mounts_work_home_and_configs(flow_config) -> None:
    invoker = OrfsInvoker(flow_config)
    argv = invoker.build_command(Path("/tmp/util50.mk"), "util50", container_name="c")
    joined = " ".join(argv)

    assert argv[0] == "docker"
    assert "--rm" in argv
    assert f"{flow_config.paths.work_home}:/work" in joined
    assert "/configs:ro" in joined
    assert "FLOW_VARIANT=util50" in joined
    assert "DESIGN_CONFIG=/configs/util50.mk" in joined
    assert "WORK_HOME=/work" in joined


def test_native_command_is_plain_make(flow_config_dict, tmp_path) -> None:
    import yaml

    from pdflow.config import FlowConfig

    flow_config_dict["execution"]["mode"] = "native"
    path = tmp_path / "flow.yaml"
    path.write_text(yaml.safe_dump(flow_config_dict), encoding="utf-8")
    config = FlowConfig.load(path, repo_root=tmp_path)

    argv = OrfsInvoker(config).build_command(Path("/x/util50.mk"), "util50")
    assert argv[0] == "make"
    assert "docker" not in argv
