"""Report-parsing tests, including malformed and truncated input."""

from __future__ import annotations

import pytest

from pdflow import parsers


# --- sign-off report -------------------------------------------------------


def test_parses_timing_metrics(finish_report: str) -> None:
    metrics = parsers.parse_finish_report(finish_report)
    assert metrics["wns_ns"] == pytest.approx(-0.25)
    assert metrics["tns_ns"] == pytest.approx(-12.50)
    assert metrics["worst_slack_ns"] == pytest.approx(-0.25)
    assert metrics["setup_violations"] == 3
    assert metrics["hold_violations"] == 0
    assert metrics["max_slew_violations"] == 1


def test_violation_counts_are_integers(finish_report: str) -> None:
    metrics = parsers.parse_finish_report(finish_report)
    assert isinstance(metrics["setup_violations"], int)
    assert isinstance(metrics["hold_violations"], int)


def test_parses_power_table(finish_report: str) -> None:
    metrics = parsers.parse_finish_report(finish_report)
    assert metrics["power_total_w"] == pytest.approx(2.45e-03)
    assert metrics["power_internal_w"] == pytest.approx(1.33e-03)
    assert metrics["power_switching_w"] == pytest.approx(1.11e-03)
    assert metrics["power_leakage_w"] == pytest.approx(1.58e-05)
    assert metrics["power_sequential_w"] == pytest.approx(6.09e-04)


def test_virtual_clock_is_skipped(finish_report: str) -> None:
    # vclk_* reports fmax = inf; using it would poison the metric.
    metrics = parsers.parse_finish_report(finish_report)
    assert metrics["fmax_mhz"] == pytest.approx(2252.30)
    assert metrics["clock_period_min_ns"] == pytest.approx(0.44)


def test_section_splitting_keys_off_the_metric_name(finish_report: str) -> None:
    sections = parsers.split_report_sections(finish_report)
    assert "report_wns" in sections
    assert "report_power" in sections
    assert sections["report_wns"] == ["wns max -0.25"]


@pytest.mark.parametrize("text", ["", "   \n\n  ", "no sections here at all"])
def test_empty_or_unstructured_report_yields_no_metrics(text: str) -> None:
    assert parsers.parse_finish_report(text) == {}


def test_truncated_report_returns_what_it_could_read() -> None:
    # A run killed mid-report must not raise; it must yield partial data so the
    # collector can mark the record incomplete.
    truncated = (
        "==========================================================================\n"
        "finish report_wns\n"
        "--------------------------------------------------------------------------\n"
        "wns max -0.5\n"
        "==========================================================================\n"
        "finish report_tns\n"
    )
    metrics = parsers.parse_finish_report(truncated)
    assert metrics["wns_ns"] == pytest.approx(-0.5)
    assert "tns_ns" not in metrics  # section present but empty -> absent, not zero


def test_garbage_numbers_are_ignored_not_defaulted() -> None:
    text = (
        "==========================================================================\n"
        "finish report_wns\n"
        "--------------------------------------------------------------------------\n"
        "wns max NOT_A_NUMBER\n"
    )
    assert "wns_ns" not in parsers.parse_finish_report(text)


# --- routing ---------------------------------------------------------------


def test_parses_global_route(grt_log: str) -> None:
    metrics = parsers.parse_global_route_log(grt_log)
    assert metrics["global_route_wirelength_um"] == pytest.approx(6421)
    assert metrics["routed_nets"] == 617
    assert metrics["congestion_total_usage_pct"] == pytest.approx(21.71)
    assert metrics["congestion_overflow_h"] == 2
    assert metrics["congestion_overflow_v"] == 1
    assert metrics["congestion_overflow_total"] == 3
    assert metrics["congestion_peak_layer_usage_pct"] == pytest.approx(59.04)


def test_detailed_route_takes_the_final_iteration(drt_log: str) -> None:
    # 59 -> 20 -> 0 violations and 3679 -> 3619 -> 3625 um across iterations.
    metrics = parsers.parse_detailed_route_log(drt_log)
    assert metrics["drc_violations"] == 0
    assert metrics["detailed_route_wirelength_um"] == pytest.approx(3625)


def test_parses_antenna_and_layers(drt_log: str) -> None:
    metrics = parsers.parse_detailed_route_log(drt_log)
    assert metrics["antenna_net_violations"] == 0
    assert metrics["antenna_pin_violations"] == 0
    # metal1 has 0 um, so only 3 layers actually carry wire.
    assert metrics["routed_layer_count"] == pytest.approx(3)

    layers = parsers.parse_layer_wirelength(drt_log)
    assert layers["metal2"] == pytest.approx(1628)
    assert layers["metal1"] == pytest.approx(0)


def test_missing_congestion_table_is_not_an_error() -> None:
    assert parsers.parse_congestion_table("nothing to see here") == {}


# --- placement density -----------------------------------------------------


def test_detects_density_clamping(gpl_log: str) -> None:
    metrics = parsers.parse_global_place_log(gpl_log)
    assert metrics["place_density_requested"] == pytest.approx(0.7)
    assert metrics["place_density_effective"] == pytest.approx(0.87)
    assert metrics["place_density_clamped"] == 1


def test_unclamped_density_is_flagged_as_such() -> None:
    text = (
        "global_placement -density 0.85 -pad_left 0\n"
        "[INFO GPL-0023] Placement target density:       0.8500\n"
    )
    metrics = parsers.parse_global_place_log(text)
    assert metrics["place_density_effective"] == pytest.approx(0.85)
    assert metrics["place_density_clamped"] == 0


# --- area ------------------------------------------------------------------


def test_design_area_takes_the_last_occurrence() -> None:
    text = "Design area 627 um^2 58% utilization.\nDesign area 683 um^2 63% utilization.\n"
    metrics = parsers.parse_design_area(text)
    assert metrics["design_area_um2"] == pytest.approx(683)
    assert metrics["achieved_utilization_pct"] == pytest.approx(63)


# --- runtime ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [("0:32.15", 32.15), ("1:02.00", 62.0), ("1:00:00", 3600.0), ("0:00.22", 0.22)],
)
def test_parses_elapsed_times(text: str, expected: float) -> None:
    assert parsers.parse_hms(text) == pytest.approx(expected)


def test_rejects_malformed_elapsed_time() -> None:
    assert parsers.parse_hms("not:a:time") is None
    assert parsers.parse_hms("1:2:3:4") is None


def test_stage_trailer_extracts_runtime_and_memory(drt_log: str) -> None:
    runtime = parsers.parse_stage_trailer("5_2_route", drt_log)
    assert runtime is not None
    assert runtime.elapsed_s == pytest.approx(32.15)
    assert runtime.cpu_s == pytest.approx(35.79 + 14.18)
    assert runtime.peak_memory_mb == pytest.approx(976464 / 1024.0)


def test_log_without_trailer_yields_no_runtime() -> None:
    assert parsers.parse_stage_trailer("x", "just some log lines\n") is None


@pytest.mark.parametrize(
    ("stage", "phase"),
    [
        ("1_2_yosys", "synthesis"),
        ("2_4_floorplan_pdn", "floorplan"),
        ("3_3_place_gp", "placement"),
        ("4_1_cts", "cts"),
        ("5_2_route", "routing"),
        ("6_report", "finish"),
        ("weird_name", "other"),
    ],
)
def test_stage_phase_classification(stage: str, phase: str) -> None:
    assert parsers.phase_for_stage(stage) == phase


def test_runtime_rollup_sums_per_phase() -> None:
    runtimes = [
        parsers.StageRuntime("3_1_place_gp", 2.0, peak_memory_mb=100.0),
        parsers.StageRuntime("3_3_place_gp", 3.0, peak_memory_mb=300.0),
        parsers.StageRuntime("5_2_route", 30.0, peak_memory_mb=900.0),
    ]
    summary = parsers.summarise_runtimes(runtimes)
    assert summary["runtime_placement_s"] == pytest.approx(5.0)
    assert summary["runtime_routing_s"] == pytest.approx(30.0)
    assert summary["runtime_stages_total_s"] == pytest.approx(35.0)
    assert summary["peak_memory_mb"] == pytest.approx(900.0)  # max, not sum


def test_runtime_rollup_of_nothing_is_zero() -> None:
    summary = parsers.summarise_runtimes([])
    assert summary["runtime_stages_total_s"] == 0.0


# --- numeric helper --------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [("1.5", 1.5), (" -2e3 ", -2000.0), ("", None), ("abc", None), (None, None)],
)
def test_to_float(text, expected) -> None:
    assert parsers.to_float(text) == (pytest.approx(expected) if expected is not None else None)


def test_to_float_handles_infinity() -> None:
    assert parsers.to_float("inf") == float("inf")
    assert parsers.to_float("-inf") == float("-inf")
