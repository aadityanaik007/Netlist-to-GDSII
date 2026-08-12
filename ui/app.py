"""Streamlit UI for the Netlist-to-GDSII Physical Design Optimizer.

Three areas, as small as the job allows:

  Input      -- pick a design (or upload a netlist), set parameters, Run Flow
  Progress   -- which physical-design stage is running right now
  Results    -- metrics for this run, a recommendation, and a comparison table

Deliberately thin: it calls the same `pdflow` orchestration and the same C++
`pd_analyzer` binary the command line uses. No metric is computed here and no
scoring logic is duplicated -- the UI only displays what the pipeline produced.

Run with:  streamlit run ui/app.py
"""

from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import streamlit as st

# Make `pdflow` importable when Streamlit runs this file directly.
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT / "python") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "python"))

from pdflow.analyzer import (  # noqa: E402
    AnalyzerError,
    RankedEntry,
    analyzer_available,
    describe_recommendation,
    rank_experiments,
)
from pdflow.config import ConfigError, FlowConfig, default_flow_config_path  # noqa: E402
from pdflow.experiments import Experiment, make_experiment_id  # noqa: E402
from pdflow.logging_setup import configure_logging  # noqa: E402
from pdflow.metrics import MetricRecord, collect_from_config, write_csv, write_json  # noqa: E402
from pdflow.orfs import OrfsExecutionError, OrfsInvoker  # noqa: E402
from pdflow.paths import variant_paths  # noqa: E402
from pdflow.progress import StageState, probe_progress  # noqa: E402
from pdflow.runner import ExperimentRunner, RunRecord  # noqa: E402

POLL_SECONDS = 2.0

#: Metrics shown in the results panel: (key, label, format string).
RESULT_METRICS: tuple[tuple[str, str, str], ...] = (
    ("wns_ns", "WNS", "{:.4f} ns"),
    ("tns_ns", "TNS", "{:.4f} ns"),
    ("setup_violations", "Setup viol", "{:.0f}"),
    ("hold_violations", "Hold viol", "{:.0f}"),
    ("detailed_route_wirelength_um", "Wirelength", "{:.0f} um"),
    ("congestion_total_usage_pct", "Congestion", "{:.2f} %"),
    ("achieved_utilization_pct", "Utilization", "{:.1f} %"),
    ("runtime_total_s", "Runtime", "{:.1f} s"),
    ("power_total_w", "Power", "{:.6f} W"),
    ("design_area_um2", "Area", "{:.0f} um2"),
)


# ---------------------------------------------------------------------------
# Run handle
# ---------------------------------------------------------------------------


@dataclass
class RunHandle:
    """Owns one background flow run.

    The worker thread mutates *this object*, never ``st.session_state``:
    Streamlit's session state is bound to the script-run context and is not safe
    to write from a thread that has none.
    """

    experiment: Experiment
    record: RunRecord | None = None
    error: str | None = None
    thread: threading.Thread | None = field(default=None, repr=False)

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    @property
    def succeeded(self) -> bool:
        return self.record is not None and self.record.succeeded

    def start(self, config: FlowConfig) -> None:
        runner = ExperimentRunner(config)

        def worker() -> None:
            try:
                self.record = runner.run_one(self.experiment)
            except Exception as exc:  # noqa: BLE001 - surfaced in the UI
                self.error = f"{type(exc).__name__}: {exc}"

        self.thread = threading.Thread(
            target=worker, name=f"flow-{self.experiment.exp_id}", daemon=True
        )
        self.thread.start()


# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------

st.set_page_config(page_title="Netlist-to-GDSII PD Optimizer", layout="wide")
configure_logging()


@st.cache_resource
def load_config() -> FlowConfig:
    return FlowConfig.load(default_flow_config_path(_REPO_ROOT), repo_root=_REPO_ROOT)


try:
    config = load_config()
except ConfigError as exc:
    st.error(f"Configuration error: {exc}")
    st.stop()

if "handle" not in st.session_state:
    st.session_state.handle = None
if "launch_error" not in st.session_state:
    st.session_state.launch_error = None

handle: RunHandle | None = st.session_state.handle


# ---------------------------------------------------------------------------
# Data helpers
# ---------------------------------------------------------------------------


def completed_runs() -> list[RunRecord]:
    """Every run with a persisted record, newest first."""
    runs_dir = config.paths.analysis_dir / "runs"
    if not runs_dir.is_dir():
        return []
    records = [
        record
        for status_file in runs_dir.glob("*/status.json")
        if (record := RunRecord.from_json(status_file)) is not None
    ]
    records.sort(key=lambda r: r.finished_at or "", reverse=True)
    return records


@st.cache_data(show_spinner=False)
def analyse(fingerprint: tuple[tuple[str, str], ...]) -> tuple[list[MetricRecord], Any]:
    """Collect metrics for all successful runs and rank them with the C++ engine.

    ``fingerprint`` is (experiment_id, finished_at) for each successful run. It
    is the cache key: the expensive work (parsing every report, plus a container
    launch for the analyzer) only redoes itself when a run actually completes,
    not on every widget interaction.
    """
    ids = [experiment_id for experiment_id, _ in fingerprint]
    by_id = {r.experiment_id: r for r in completed_runs()}

    metric_records = [
        collect_from_config(
            config,
            experiment_id=experiment_id,
            variables=by_id[experiment_id].variables,
            status=by_id[experiment_id].status,
            wall_clock_s=by_id[experiment_id].duration_s,
        )
        for experiment_id in ids
        if experiment_id in by_id
    ]
    if not metric_records:
        return [], None

    metrics_path = config.paths.analysis_dir / "metrics.json"
    write_json(metric_records, metrics_path)
    write_csv(metric_records, config.paths.analysis_dir / "metrics.csv")

    if not analyzer_available(config):
        return metric_records, "not-built"
    try:
        ranking = rank_experiments(
            config,
            metrics_path=metrics_path,
            ranking_path=config.paths.analysis_dir / "ranking.json",
            weights_path=_REPO_ROOT / "configs" / "weights.json",
        )
    except AnalyzerError as exc:
        return metric_records, f"error:{exc}"
    return metric_records, ranking


def metric_value(record: MetricRecord, key: str) -> float | None:
    value = record.metrics.get(key)
    return float(value) if isinstance(value, (int, float)) else None


# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------

st.title("Netlist-to-GDSII Physical Design Optimizer")
st.caption(
    "Takes a synthesized gate-level netlist through OpenROAD "
    "(floorplanning → placement → CTS → routing → static timing analysis), then "
    "compares configurations. All physical design is performed by OpenROAD and "
    "OpenSTA; this tool orchestrates the runs, measures them, and ranks them."
)


# ---------------------------------------------------------------------------
# 1. INPUT
# ---------------------------------------------------------------------------

with st.sidebar:
    st.header("1. Input")

    st.selectbox(
        "Design",
        [f"{config.design.name} ({config.design.platform})"],
        help="The reference design from configs/flow.yaml. gcd on Nangate45 is the "
             "verified design.",
        disabled=True,
    )

    uploaded = st.file_uploader(
        "…or upload a synthesized netlist (.v)",
        type=["v"],
        help=(
            "Optional. Must already be synthesized to Nangate45 standard cells with "
            "the same top module name as the selected design. ORFS then skips "
            "synthesis and uses this netlist directly (SYNTH_NETLIST_FILES). Because "
            "synthesis is skipped, the clock period affects place-and-route and "
            "timing analysis only."
        ),
    )

    st.subheader("Parameters")
    core_utilization = st.slider(
        "Core utilization (%)", 20, 90, 50, 5,
        help="How much of the core area the cells may occupy. Lower = roomier chip, "
             "easier to route, but more silicon area.",
    )
    place_density = st.slider(
        "Placement density", 0.30, 0.95, 0.85, 0.05,
        help="Target density the global placer spreads cells to. OpenROAD raises this "
             "automatically if the design cannot physically fit at the requested value.",
    )
    clock_period = st.slider(
        "Target clock period (ns)", 0.25, 1.00, 0.46, 0.01,
        help="The clock the design must meet. Smaller = faster chip, harder timing. "
             "gcd's stock constraint is 0.46 ns; below about 0.44 ns it starts to fail.",
    )

    identity = {
        "CORE_UTILIZATION": core_utilization,
        "PLACE_DENSITY": place_density,
        "CLOCK_PERIOD_NS": clock_period,
    }
    experiment_id = make_experiment_id(identity)
    st.caption(f"Experiment id: `{experiment_id}`")

    existing = next((r for r in completed_runs() if r.experiment_id == experiment_id), None)
    if existing is not None:
        st.info(f"Already ran ({existing.status}). Running again replaces it.")

    busy = handle is not None and handle.running
    # `width="stretch"` replaces the deprecated `use_container_width=True`.
    run_clicked = st.button("▶ Run Flow", type="primary", disabled=busy, width="stretch")
    if busy:
        st.warning(f"Running `{handle.experiment.exp_id}`…")

    st.divider()
    st.caption(
        f"Backend: **{config.execution.mode}** "
        f"({config.execution.docker.image if config.execution.mode == 'docker' else 'native'})\n\n"
        f"Analyzer built: **{'yes' if analyzer_available(config) else 'no'}**"
    )

if run_clicked:
    variables: dict[str, str] = {
        "CORE_UTILIZATION": str(core_utilization),
        "PLACE_DENSITY": str(place_density),
        "CLOCK_PERIOD_NS": str(clock_period),
        # Required, or ORFS ignores PLACE_DENSITY entirely (BUILD_JOURNAL Step 7).
        "PLACE_DENSITY_LB_ADDON": "",
    }
    if uploaded is not None:
        netlist_dir = config.paths.generated_configs / "netlists"
        netlist_dir.mkdir(parents=True, exist_ok=True)
        target = netlist_dir / f"{experiment_id}.v"
        target.write_bytes(uploaded.getvalue())
        # ORFS copies this straight to 1_2_yosys.v and skips synthesis.
        variables["SYNTH_NETLIST_FILES"] = f"/configs/netlists/{target.name}"

    new_handle = RunHandle(Experiment(exp_id=experiment_id, variables=variables, origin="ui"))
    try:
        OrfsInvoker(config).preflight()
        new_handle.start(config)
        st.session_state.handle = new_handle
        st.session_state.launch_error = None
    except OrfsExecutionError as exc:
        st.session_state.launch_error = str(exc)
    st.rerun()


# ---------------------------------------------------------------------------
# 2. EXECUTION PROGRESS
# ---------------------------------------------------------------------------

st.header("2. Execution Progress")

if st.session_state.launch_error:
    st.error(st.session_state.launch_error)

if handle is None:
    st.info("No run yet. Set parameters in the sidebar and press **Run Flow**.")
else:
    running = handle.running
    progress = probe_progress(
        variant_paths(config, handle.experiment.exp_id),
        finished=not running,
        succeeded=handle.succeeded,
    )

    st.progress(
        progress.fraction,
        text=f"`{handle.experiment.exp_id}` — {progress.fraction * 100:.0f}%",
    )

    for column, stage in zip(st.columns(len(progress.stages)), progress.stages):
        with column:
            if stage.state is StageState.COMPLETE:
                suffix = f" ({stage.elapsed_s:.1f}s)" if stage.elapsed_s is not None else ""
                st.success(f"**{stage.label}**\n\n✓ Complete{suffix}")
            elif stage.state is StageState.RUNNING:
                st.warning(f"**{stage.label}**\n\n▶ Running…")
            elif stage.state is StageState.FAILED:
                st.error(f"**{stage.label}**\n\n✗ Failed")
            else:
                st.info(f"**{stage.label}**\n\n· Pending")

    if running:
        time.sleep(POLL_SECONDS)
        st.rerun()
    elif handle.error:
        st.error(f"Run could not complete: {handle.error}")
    elif handle.record is not None:
        if handle.record.succeeded:
            st.success(f"Flow complete in {handle.record.duration_s:.1f}s — reached GDSII.")
        else:
            st.error(
                f"Run {handle.record.status}. Last output:\n\n"
                f"```\n{handle.record.error_tail}\n```"
            )


# ---------------------------------------------------------------------------
# 3. RESULTS
# ---------------------------------------------------------------------------

st.header("3. Results")

if handle is not None and handle.running:
    st.caption("Results will appear when the run finishes.")
else:
    successful = [r for r in completed_runs() if r.succeeded]
    fingerprint = tuple(sorted((r.experiment_id, r.finished_at or "") for r in successful))
    metric_records, ranking = analyse(fingerprint)

    if not metric_records:
        st.info("No completed runs yet.")
    else:
        by_id = {r.experiment_id: r for r in metric_records}
        active_id = handle.experiment.exp_id if handle else None

        if active_id and active_id in by_id:
            st.subheader(f"Latest run: `{active_id}`")
            current = by_id[active_id]
            columns = st.columns(5)
            for index, (key, label, fmt) in enumerate(RESULT_METRICS):
                value = metric_value(current, key)
                with columns[index % 5]:
                    st.metric(label, fmt.format(value) if value is not None else "—")

        st.subheader("Recommendation")
        if ranking == "not-built":
            st.warning(
                "The C++ analyzer has not been built, so configurations cannot be "
                "ranked. Run: `python scripts/build_cpp.py`"
            )
        elif isinstance(ranking, str) and ranking.startswith("error:"):
            st.error(f"Ranking failed: {ranking[6:]}")
        elif ranking:
            st.markdown(describe_recommendation(ranking))
            st.caption(
                "Ranked by the C++ engine (cpp/build/pd_analyzer) with the weights in "
                "configs/weights.json. Scores are relative to the configurations "
                "compared: a metric on which every run is identical cannot "
                "discriminate, and is scored 1.0 for all of them."
            )
        else:
            st.info("Nothing rankable yet.")

        entries: list[RankedEntry] = ranking if isinstance(ranking, list) else []
        rank_by_id = {e.experiment_id: e.rank for e in entries}
        score_by_id = {e.experiment_id: e.score for e in entries}

        st.subheader("Configuration comparison")
        rows: list[dict[str, Any]] = []
        for record in metric_records:
            row: dict[str, Any] = {
                "Rank": rank_by_id.get(record.experiment_id),
                "Configuration": record.experiment_id,
                "Score": score_by_id.get(record.experiment_id),
            }
            for key, label, _ in RESULT_METRICS:
                row[label] = metric_value(record, key)
            rows.append(row)
        rows.sort(key=lambda r: (r["Rank"] is None, r["Rank"] or 0))

        st.dataframe(
            rows,
            width="stretch",
            hide_index=True,
            column_config={
                "Score": st.column_config.NumberColumn(format="%.4f"),
                "WNS": st.column_config.NumberColumn(format="%.4f"),
                "TNS": st.column_config.NumberColumn(format="%.4f"),
                "Wirelength": st.column_config.NumberColumn(format="%.0f"),
                "Congestion": st.column_config.NumberColumn(format="%.2f"),
                "Utilization": st.column_config.NumberColumn(format="%.1f"),
                "Runtime": st.column_config.NumberColumn(format="%.1f"),
                "Power": st.column_config.NumberColumn(format="%.6f"),
                "Area": st.column_config.NumberColumn(format="%.0f"),
            },
        )
        st.caption(
            f"{len(rows)} configuration(s). Every value is parsed from reports "
            "OpenROAD and OpenSTA generated — nothing is estimated or fabricated."
        )

        if active_id:
            paths = variant_paths(config, active_id)
            image = paths.reports / "final_routing.webp"
            if image.is_file():
                with st.expander("Final routed layout"):
                    st.image(str(image), caption=f"{active_id} — routed metal layers")
                    st.code(
                        "# open interactively in the OpenROAD GUI\n"
                        "docker run --rm -it -e DISPLAY=$DISPLAY "
                        "-v /tmp/.X11-unix:/tmp/.X11-unix \\\n"
                        f'  -v "{config.paths.work_home}:/work" '
                        f"{config.execution.docker.image} \\\n"
                        f"  openroad -gui /work/results/{config.design.platform}/"
                        f"{config.design.name}/{active_id}/6_final.odb",
                        language="bash",
                    )
