"""Live progress of a running physical-design flow.

The flow runs inside a container for a minute or more, and the UI needs to show
which stage it is on. Rather than parsing the child process's stdout (which is
buffered, and gone if the UI reconnects), progress is **probed from the
filesystem**.

This works because ORFS copies a canonical artifact at the end of each major
stage:

    1_synth.odb      synthesis done
    2_floorplan.odb  floorplanning done
    3_place.odb      placement done
    4_cts.odb        clock tree synthesis done
    5_route.odb      routing done
    6_final.gds      streamout + timing sign-off done

and writes each stage's log as that stage starts. So a stage with a log but no
artifact is *running*; one with the artifact is *complete*.

The upshot is that progress is stateless and can be read by any process at any
time -- including after a UI reload.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from .parsers import parse_stage_trailer
from .paths import VariantPaths

logger = logging.getLogger(__name__)


class StageState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETE = "complete"
    FAILED = "failed"

    @property
    def symbol(self) -> str:
        return {
            StageState.PENDING: "·",
            StageState.RUNNING: "▶",
            StageState.COMPLETE: "✓",
            StageState.FAILED: "✗",
        }[self]


@dataclass(frozen=True)
class StageSpec:
    """One user-visible stage of the flow."""

    key: str
    label: str
    #: Artifact (relative to the results dir) that exists once the stage is done.
    completion_artifact: str
    #: Log-name prefix identifying this stage's per-step logs.
    log_prefix: str
    description: str


#: The stages shown to the user, in execution order. Deliberately coarser than
#: ORFS's ~19 internal steps -- these are the ones worth reporting.
STAGES: tuple[StageSpec, ...] = (
    StageSpec("synthesis", "Synthesis", "1_synth.odb", "1_",
              "Compile RTL into a gate-level netlist of real library cells"),
    StageSpec("floorplan", "Floorplanning", "2_floorplan.odb", "2_",
              "Decide chip size and shape, place I/O, build the power grid"),
    StageSpec("placement", "Placement", "3_place.odb", "3_",
              "Choose an exact position for every cell; optimize timing"),
    StageSpec("cts", "Clock Tree Synthesis", "4_cts.odb", "4_",
              "Build a balanced buffer tree so the clock reaches every flip-flop together"),
    StageSpec("routing", "Routing", "5_route.odb", "5_",
              "Draw the actual metal wires connecting all the cells"),
    StageSpec("timing", "Timing Analysis", "6_final.gds", "6_",
              "Extract parasitics, run static timing analysis, write GDSII"),
)


@dataclass
class StageStatus:
    """Observed state of one stage."""

    spec: StageSpec
    state: StageState = StageState.PENDING
    elapsed_s: float | None = None

    @property
    def key(self) -> str:
        return self.spec.key

    @property
    def label(self) -> str:
        return self.spec.label

    def render(self) -> str:
        text = f"{self.state.symbol} {self.label}: {self.state.value.capitalize()}"
        if self.elapsed_s is not None:
            text += f"  ({self.elapsed_s:.1f}s)"
        return text


@dataclass
class FlowProgress:
    """Progress of an entire run."""

    stages: list[StageStatus] = field(default_factory=list)
    finished: bool = False

    @property
    def current(self) -> StageStatus | None:
        """The stage currently running, if any."""
        return next((s for s in self.stages if s.state is StageState.RUNNING), None)

    @property
    def completed_count(self) -> int:
        return sum(1 for s in self.stages if s.state is StageState.COMPLETE)

    @property
    def fraction(self) -> float:
        """0..1 completion, counting a running stage as half done.

        Half-credit keeps the bar moving during routing, which is over half the
        wall-clock time and would otherwise look stalled.
        """
        if not self.stages:
            return 0.0
        credit = float(self.completed_count)
        if self.current is not None:
            credit += 0.5
        return min(credit / len(self.stages), 1.0)

    def render(self) -> str:
        return "\n".join(s.render() for s in self.stages)


def probe_progress(
    paths: VariantPaths,
    finished: bool = False,
    succeeded: bool = False,
) -> FlowProgress:
    """Read the current state of a run from its output directory.

    Args:
        paths: the variant's ORFS directories.
        finished: True once the flow process has exited.
        succeeded: whether that exit was a success. Used to mark the stage the
            run died in as failed rather than leaving it "running" forever.
    """
    progress = FlowProgress(finished=finished)
    logs_exist = paths.logs.is_dir()
    log_names = [p.name for p in paths.stage_logs()] if logs_exist else []

    for spec in STAGES:
        status = StageStatus(spec=spec)
        artifact = paths.results / spec.completion_artifact
        started = any(name.startswith(spec.log_prefix) for name in log_names)

        if artifact.is_file() and artifact.stat().st_size > 0:
            status.state = StageState.COMPLETE
            status.elapsed_s = _stage_elapsed(paths, spec)
        elif started:
            status.state = StageState.RUNNING
        progress.stages.append(status)

    if finished and not succeeded:
        # The run is over but did not finish: whatever was in flight failed. If
        # nothing was in flight, the first incomplete stage is the culprit.
        pending_or_running = [
            s for s in progress.stages if s.state is not StageState.COMPLETE
        ]
        if pending_or_running:
            pending_or_running[0].state = StageState.FAILED
    elif finished and succeeded:
        for status in progress.stages:
            if status.state is StageState.RUNNING:
                status.state = StageState.COMPLETE

    return progress


def _stage_elapsed(paths: VariantPaths, spec: StageSpec) -> float | None:
    """Sum the per-step runtimes belonging to one user-visible stage."""
    total = 0.0
    found = False
    for log_path in paths.stage_logs():
        if not log_path.name.startswith(spec.log_prefix):
            continue
        try:
            text = log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        runtime = parse_stage_trailer(log_path.stem, text)
        if runtime is not None:
            total += runtime.elapsed_s
            found = True
    return round(total, 2) if found else None
