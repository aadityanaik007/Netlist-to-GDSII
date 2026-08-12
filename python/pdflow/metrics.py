"""Collect parsed metrics for each experiment into structured CSV / JSON.

This module is the bridge between :mod:`pdflow.parsers` (pure text -> numbers)
and the C++ analysis engine, which consumes the CSV/JSON written here.

Missing data is represented honestly: if a stage never ran, its metrics are
absent from the record and listed in ``missing_metrics``. Nothing is defaulted
to zero, because a zero WNS means "timing is met" while a missing WNS means "we
do not know" -- conflating them would corrupt the ranking.
"""

from __future__ import annotations

import csv
import json
import logging
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .config import FlowConfig
from .parsers import (
    parse_design_area,
    parse_detailed_route_log,
    parse_finish_report,
    parse_global_place_log,
    parse_global_route_log,
    parse_layer_wirelength,
    parse_stage_trailer,
    summarise_runtimes,
)
from .paths import VariantPaths, variant_paths

logger = logging.getLogger(__name__)

#: Metrics the C++ ranking engine needs in order to score a candidate. A record
#: missing any of these is reported as incomplete and excluded from ranking.
REQUIRED_METRICS: tuple[str, ...] = (
    "wns_ns",
    "tns_ns",
    "detailed_route_wirelength_um",
    "congestion_total_usage_pct",
    "runtime_total_s",
)

#: Metrics that are nice to have but whose absence is not fatal.
OPTIONAL_METRICS: tuple[str, ...] = (
    "power_total_w",
    "design_area_um2",
    "achieved_utilization_pct",
    "drc_violations",
    "fmax_mhz",
)


def _read(path: Path) -> str | None:
    """Read a text file, returning ``None`` if it is absent or unreadable."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


@dataclass
class MetricRecord:
    """All metrics for one experiment, plus provenance and completeness info."""

    experiment_id: str
    variables: dict[str, str] = field(default_factory=dict)
    status: str = "unknown"
    metrics: dict[str, float] = field(default_factory=dict)
    layer_wirelength_um: dict[str, float] = field(default_factory=dict)
    missing_metrics: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not self.missing_metrics

    def flat(self) -> dict[str, Any]:
        """Flatten to a single row for CSV export."""
        row: dict[str, Any] = {
            "experiment_id": self.experiment_id,
            "status": self.status,
            "complete": int(self.complete),
        }
        for key, value in sorted(self.variables.items()):
            row[f"param_{key.lower()}"] = value
        row.update({k: self.metrics[k] for k in sorted(self.metrics)})
        return row


def collect_metrics(
    experiment_id: str,
    paths: VariantPaths,
    variables: Mapping[str, str] | None = None,
    status: str = "unknown",
    wall_clock_s: float | None = None,
) -> MetricRecord:
    """Parse every available report for one experiment.

    Args:
        experiment_id: the ORFS ``FLOW_VARIANT`` / record key.
        paths: where this experiment's ORFS output lives.
        variables: the parameters that defined this experiment.
        status: outcome recorded by the runner ("success", "failed", ...).
        wall_clock_s: end-to-end runtime measured by the runner. Used as the
            authoritative ``runtime_total_s`` when available, since it includes
            container startup and Make overhead that per-stage logs do not.
    """
    record = MetricRecord(
        experiment_id=experiment_id,
        variables=dict(variables or {}),
        status=status,
    )
    metrics: dict[str, float] = {}

    # --- sign-off timing + power -------------------------------------------
    text = _read(paths.finish_report)
    if text is not None:
        metrics.update(parse_finish_report(text))
        record.sources.append(paths.finish_report.name)

    # --- placement ----------------------------------------------------------
    text = _read(paths.global_place_log)
    if text is not None:
        metrics.update(parse_global_place_log(text))
        record.sources.append(paths.global_place_log.name)

    # --- routing ------------------------------------------------------------
    text = _read(paths.global_route_log)
    if text is not None:
        metrics.update(parse_global_route_log(text))
        record.sources.append(paths.global_route_log.name)

    text = _read(paths.detailed_route_log)
    if text is not None:
        metrics.update(parse_detailed_route_log(text))
        record.layer_wirelength_um = parse_layer_wirelength(text)
        record.sources.append(paths.detailed_route_log.name)

    # --- area / utilization -------------------------------------------------
    # The final design area appears in the last stage log that prints it; prefer
    # 6_report.log, and fall back to the detailed route log for partial runs.
    for candidate in (paths.final_report_log, paths.detailed_route_log):
        text = _read(candidate)
        if text is None:
            continue
        area = parse_design_area(text)
        if area:
            metrics.update(area)
            if candidate.name not in record.sources:
                record.sources.append(candidate.name)
            break

    # --- DRC ----------------------------------------------------------------
    # An empty 5_route_drc.rpt is OpenROAD's way of saying "no violations".
    if "drc_violations" not in metrics and paths.drc_report.is_file():
        metrics["drc_violations"] = 0 if paths.drc_report.stat().st_size == 0 else -1
        record.sources.append(paths.drc_report.name)

    # --- runtimes -----------------------------------------------------------
    runtimes = []
    for log_path in paths.stage_logs():
        text = _read(log_path)
        if text is None:
            continue
        runtime = parse_stage_trailer(log_path.stem, text)
        if runtime is not None:
            runtimes.append(runtime)
    if runtimes:
        metrics.update(summarise_runtimes(runtimes))

    if wall_clock_s is not None:
        metrics["runtime_total_s"] = round(wall_clock_s, 3)
    elif "runtime_stages_total_s" in metrics:
        # Fall back to the sum of stage runtimes when the runner's wall clock is
        # unavailable (e.g. metrics collected from a pre-existing results tree).
        metrics["runtime_total_s"] = metrics["runtime_stages_total_s"]

    # --- derived ------------------------------------------------------------
    if paths.flow_completed():
        metrics["reached_gdsii"] = 1
    else:
        metrics["reached_gdsii"] = 0

    record.metrics = metrics
    record.missing_metrics = [m for m in REQUIRED_METRICS if m not in metrics]
    if record.missing_metrics:
        logger.warning(
            "experiment %s is missing required metric(s): %s",
            experiment_id,
            ", ".join(record.missing_metrics),
        )
    return record


def collect_from_config(
    config: FlowConfig,
    experiment_id: str,
    variables: Mapping[str, str] | None = None,
    status: str = "unknown",
    wall_clock_s: float | None = None,
) -> MetricRecord:
    """Convenience wrapper resolving paths from a :class:`FlowConfig`."""
    return collect_metrics(
        experiment_id=experiment_id,
        paths=variant_paths(config, experiment_id),
        variables=variables,
        status=status,
        wall_clock_s=wall_clock_s,
    )


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def write_json(records: Sequence[MetricRecord], path: Path) -> Path:
    """Write the full, nested metric set (the C++ analyzer's preferred input)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": "pdflow.metrics/1",
        "required_metrics": list(REQUIRED_METRICS),
        "optional_metrics": list(OPTIONAL_METRICS),
        "experiments": [asdict(r) for r in records],
    }
    path.write_text(json.dumps(payload, indent=2, sort_keys=False), encoding="utf-8")
    logger.info("wrote %s (%d experiment(s))", path, len(records))
    return path


def write_csv(records: Sequence[MetricRecord], path: Path) -> Path:
    """Write a flat CSV.

    The union of all metric keys forms the header, so a run that produced fewer
    metrics still lines up column-wise; absent values are written as the empty
    string, which the C++ CSV reader treats as missing (not zero).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [r.flat() for r in records]
    columns: list[str] = []
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)

    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, restval="")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    logger.info("wrote %s (%d row(s), %d column(s))", path, len(rows), len(columns))
    return path


def summarise(records: Iterable[MetricRecord]) -> str:
    """Human-readable one-line-per-experiment summary for the console."""
    lines = [
        f"{'experiment':<24} {'status':<9} {'WNS(ns)':>9} {'TNS(ns)':>10} "
        f"{'WL(um)':>9} {'cong%':>7} {'time(s)':>8}"
    ]
    lines.append("-" * len(lines[0]))
    for record in records:
        met = record.metrics

        def show(key: str, fmt: str, width: int) -> str:
            value = met.get(key)
            return format(value, fmt).rjust(width) if value is not None else "-".rjust(width)

        lines.append(
            f"{record.experiment_id:<24} {record.status:<9} "
            f"{show('wns_ns', '.4f', 9)} {show('tns_ns', '.4f', 10)} "
            f"{show('detailed_route_wirelength_um', '.0f', 9)} "
            f"{show('congestion_total_usage_pct', '.2f', 7)} "
            f"{show('runtime_total_s', '.1f', 8)}"
        )
    return "\n".join(lines)
