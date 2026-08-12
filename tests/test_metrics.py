"""Metric collection, completeness validation and export."""

from __future__ import annotations

import csv
import json

import pytest

from conftest import write_variant_logs
from pdflow.metrics import (
    REQUIRED_METRICS,
    MetricRecord,
    collect_from_config,
    summarise,
    write_csv,
    write_json,
)


def test_collects_every_metric_family(flow_config) -> None:
    write_variant_logs(flow_config.paths.work_home, "util50")
    record = collect_from_config(
        flow_config, "util50", variables={"CORE_UTILIZATION": "50"},
        status="success", wall_clock_s=71.6,
    )

    assert record.complete
    assert record.metrics["wns_ns"] == pytest.approx(-0.25)          # timing
    assert record.metrics["detailed_route_wirelength_um"] == pytest.approx(3625)
    assert record.metrics["congestion_total_usage_pct"] == pytest.approx(21.71)
    assert record.metrics["power_total_w"] == pytest.approx(2.45e-03)  # PPA
    assert record.metrics["design_area_um2"] == pytest.approx(683)
    assert record.metrics["runtime_total_s"] == pytest.approx(71.6)
    assert record.metrics["place_density_clamped"] == 1
    assert record.metrics["reached_gdsii"] == 1


def test_wall_clock_overrides_summed_stage_time(flow_config) -> None:
    # The runner's wall clock includes container startup and make overhead that
    # the per-stage logs cannot see, so it is authoritative.
    write_variant_logs(flow_config.paths.work_home, "v")
    record = collect_from_config(flow_config, "v", status="success", wall_clock_s=99.0)
    assert record.metrics["runtime_total_s"] == pytest.approx(99.0)
    assert record.metrics["runtime_stages_total_s"] != pytest.approx(99.0)


def test_falls_back_to_stage_total_without_wall_clock(flow_config) -> None:
    write_variant_logs(flow_config.paths.work_home, "v")
    record = collect_from_config(flow_config, "v", status="success")
    assert record.metrics["runtime_total_s"] == pytest.approx(
        record.metrics["runtime_stages_total_s"]
    )


def test_missing_results_produce_an_incomplete_record(flow_config) -> None:
    # Nothing written at all: the experiment never ran.
    record = collect_from_config(flow_config, "never_ran", status="failed")
    assert not record.complete
    assert set(record.missing_metrics) == set(REQUIRED_METRICS)
    assert record.metrics["reached_gdsii"] == 0


def test_partial_run_reports_exactly_what_is_missing(flow_config) -> None:
    work = flow_config.paths.work_home
    logs = work / "logs" / "nangate45" / "gcd" / "partial"
    logs.mkdir(parents=True)
    # Placement ran; routing never did.
    (logs / "3_3_place_gp.log").write_text(
        "[INFO GPL-0023] Placement target density:       0.8500\n", encoding="utf-8"
    )
    record = collect_from_config(flow_config, "partial", status="failed")

    assert not record.complete
    assert "detailed_route_wirelength_um" in record.missing_metrics
    assert "congestion_total_usage_pct" in record.missing_metrics
    # And crucially, nothing was invented for them.
    assert "detailed_route_wirelength_um" not in record.metrics


def test_empty_drc_report_means_zero_violations(flow_config) -> None:
    work = flow_config.paths.work_home
    reports = work / "reports" / "nangate45" / "gcd" / "clean"
    reports.mkdir(parents=True)
    (reports / "5_route_drc.rpt").write_text("", encoding="utf-8")
    record = collect_from_config(flow_config, "clean", status="success")
    assert record.metrics["drc_violations"] == 0


def test_missing_gds_means_flow_did_not_finish(flow_config) -> None:
    write_variant_logs(flow_config.paths.work_home, "nogds", with_gds=False)
    record = collect_from_config(flow_config, "nogds", status="failed")
    assert record.metrics["reached_gdsii"] == 0


# --- export ----------------------------------------------------------------


def _records() -> list[MetricRecord]:
    full = MetricRecord(
        experiment_id="a",
        variables={"CORE_UTILIZATION": "50"},
        status="success",
        metrics={"wns_ns": -0.25, "detailed_route_wirelength_um": 3625.0},
    )
    partial = MetricRecord(
        experiment_id="b",
        variables={"CORE_UTILIZATION": "60"},
        status="failed",
        metrics={"wns_ns": -1.0},
        missing_metrics=["detailed_route_wirelength_um"],
    )
    return [full, partial]


def test_json_export_round_trips(tmp_path) -> None:
    path = write_json(_records(), tmp_path / "metrics.json")
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["schema"] == "pdflow.metrics/1"
    assert len(payload["experiments"]) == 2
    assert payload["experiments"][0]["metrics"]["wns_ns"] == pytest.approx(-0.25)
    assert payload["experiments"][1]["missing_metrics"] == [
        "detailed_route_wirelength_um"
    ]


def test_csv_uses_the_union_of_columns_and_leaves_gaps_empty(tmp_path) -> None:
    path = write_csv(_records(), tmp_path / "metrics.csv")
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))

    assert rows[0]["experiment_id"] == "a"
    assert rows[0]["param_core_utilization"] == "50"
    # The incomplete record keeps the column but leaves it empty -- an empty cell
    # means "not measured", which the C++ reader distinguishes from 0.
    assert rows[1]["detailed_route_wirelength_um"] == ""
    assert rows[0]["complete"] == "1"
    assert rows[1]["complete"] == "0"


def test_summary_marks_absent_values_with_a_dash() -> None:
    text = summarise(_records())
    assert "a" in text and "b" in text
    assert "-" in text
