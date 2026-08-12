"""Live stage-progress probing, and the C++ analyzer bridge."""

from __future__ import annotations

import json

import pytest

from pdflow.analyzer import (
    AnalyzerError,
    RankedEntry,
    ScoreTerm,
    describe_recommendation,
    load_ranking,
)
from pdflow.paths import variant_paths
from pdflow.progress import STAGES, StageState, probe_progress


def _mark(paths, *, logs: list[str] = (), artifacts: list[str] = ()) -> None:
    """Create stage logs and completion artifacts to simulate flow progress."""
    paths.logs.mkdir(parents=True, exist_ok=True)
    paths.results.mkdir(parents=True, exist_ok=True)
    for name in logs:
        (paths.logs / name).write_text("some log output\n", encoding="utf-8")
    for name in artifacts:
        (paths.results / name).write_text("artifact payload", encoding="utf-8")


def test_nothing_started_means_all_pending(flow_config) -> None:
    progress = probe_progress(variant_paths(flow_config, "v"))
    assert len(progress.stages) == len(STAGES)
    assert all(s.state is StageState.PENDING for s in progress.stages)
    assert progress.fraction == 0.0
    assert progress.current is None


def test_a_log_without_its_artifact_means_running(flow_config) -> None:
    paths = variant_paths(flow_config, "v")
    _mark(paths, logs=["1_1_yosys.log"])
    progress = probe_progress(paths)
    assert progress.stages[0].state is StageState.RUNNING
    assert progress.current is not None
    assert progress.current.key == "synthesis"


def test_artifact_present_means_complete(flow_config) -> None:
    paths = variant_paths(flow_config, "v")
    _mark(paths, logs=["1_synth.log"], artifacts=["1_synth.odb"])
    progress = probe_progress(paths)
    assert progress.stages[0].state is StageState.COMPLETE
    assert progress.completed_count == 1


def test_mid_flow_state_matches_the_expected_report(flow_config) -> None:
    """The exact shape the UI renders: earlier stages done, one running, rest pending."""
    paths = variant_paths(flow_config, "v")
    _mark(
        paths,
        logs=["1_synth.log", "2_1_floorplan.log", "3_3_place_gp.log", "4_1_cts.log"],
        artifacts=["1_synth.odb", "2_floorplan.odb", "3_place.odb"],
    )
    progress = probe_progress(paths)
    states = {s.key: s.state for s in progress.stages}

    assert states["synthesis"] is StageState.COMPLETE
    assert states["floorplan"] is StageState.COMPLETE
    assert states["placement"] is StageState.COMPLETE
    assert states["cts"] is StageState.RUNNING
    assert states["routing"] is StageState.PENDING
    assert states["timing"] is StageState.PENDING


def test_an_empty_artifact_does_not_count_as_complete(flow_config) -> None:
    paths = variant_paths(flow_config, "v")
    paths.results.mkdir(parents=True, exist_ok=True)
    paths.logs.mkdir(parents=True, exist_ok=True)
    (paths.logs / "1_synth.log").write_text("x", encoding="utf-8")
    (paths.results / "1_synth.odb").write_text("", encoding="utf-8")
    assert probe_progress(paths).stages[0].state is StageState.RUNNING


def test_fraction_gives_a_running_stage_half_credit(flow_config) -> None:
    paths = variant_paths(flow_config, "v")
    _mark(paths, logs=["1_synth.log", "2_1_floorplan.log"], artifacts=["1_synth.odb"])
    # 1 of 6 complete + half credit for the running one.
    assert probe_progress(paths).fraction == pytest.approx(1.5 / 6)


def test_finished_and_failed_marks_the_stage_it_died_in(flow_config) -> None:
    paths = variant_paths(flow_config, "v")
    _mark(paths, logs=["1_synth.log", "2_1_floorplan.log"], artifacts=["1_synth.odb"])
    progress = probe_progress(paths, finished=True, succeeded=False)
    assert progress.stages[0].state is StageState.COMPLETE
    assert progress.stages[1].state is StageState.FAILED
    assert progress.stages[2].state is StageState.PENDING


def test_finished_and_succeeded_leaves_nothing_running(flow_config) -> None:
    paths = variant_paths(flow_config, "v")
    _mark(paths, logs=[f"{i}_x.log" for i in range(1, 7)],
          artifacts=[s.completion_artifact for s in STAGES])
    progress = probe_progress(paths, finished=True, succeeded=True)
    assert all(s.state is StageState.COMPLETE for s in progress.stages)
    assert progress.fraction == 1.0


def test_elapsed_time_is_summed_from_the_log_trailers(flow_config) -> None:
    paths = variant_paths(flow_config, "v")
    paths.logs.mkdir(parents=True, exist_ok=True)
    paths.results.mkdir(parents=True, exist_ok=True)
    trailer = "Elapsed time: 0:{:05.2f}[h:]min:sec. CPU time: user 1 sys 1 (10%). Peak memory: 1024KB."
    (paths.logs / "3_1_place_gp.log").write_text(trailer.format(2.0), encoding="utf-8")
    (paths.logs / "3_3_place_gp.log").write_text(trailer.format(3.5), encoding="utf-8")
    (paths.results / "3_place.odb").write_text("x", encoding="utf-8")

    placement = next(s for s in probe_progress(paths).stages if s.key == "placement")
    assert placement.state is StageState.COMPLETE
    assert placement.elapsed_s == pytest.approx(5.5)


def test_render_produces_the_documented_report(flow_config) -> None:
    paths = variant_paths(flow_config, "v")
    _mark(paths, logs=["1_synth.log", "2_1_floorplan.log"], artifacts=["1_synth.odb"])
    text = probe_progress(paths).render()
    assert "Synthesis: Complete" in text
    assert "Floorplanning: Running" in text
    assert "Routing: Pending" in text


# --- analyzer bridge -------------------------------------------------------


def _entry(experiment_id: str, rank: int, score: float, **metrics: float) -> RankedEntry:
    return RankedEntry(
        rank=rank,
        experiment_id=experiment_id,
        score=score,
        weight_covered=1.0,
        terms=[
            ScoreTerm(metric=k, present=True, raw=v, normalized=n, weight=0.5,
                      contribution=0.5 * n)
            for k, (v, n) in metrics.items()
        ],
    )


def test_loads_a_ranking_file(tmp_path) -> None:
    path = tmp_path / "ranking.json"
    path.write_text(
        json.dumps({
            "schema": "pdo.ranking/1",
            "ranking": [{
                "rank": 1, "experiment_id": "a", "score": 0.9, "weight_covered": 1.0,
                "terms": [{"metric": "wns_ns", "present": True, "raw": 0.0,
                           "normalized": 1.0, "weight": 0.45, "contribution": 0.45}],
            }],
        }),
        encoding="utf-8",
    )
    entries = load_ranking(path)
    assert len(entries) == 1
    assert entries[0].experiment_id == "a"
    assert entries[0].terms[0].metric == "wns_ns"
    assert entries[0].term_value("wns_ns") == pytest.approx(0.0)
    assert entries[0].term_value("absent") is None


def test_malformed_ranking_file_raises(tmp_path) -> None:
    path = tmp_path / "ranking.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(AnalyzerError):
        load_ranking(path)
    with pytest.raises(AnalyzerError):
        load_ranking(tmp_path / "missing.json")


def test_recommendation_names_only_discriminating_metrics() -> None:
    # Both tie on wns_ns, so it must NOT be cited as a reason `a` won.
    entries = [
        _entry("a", 1, 0.90, wns_ns=(0.0, 1.0), detailed_route_wirelength_um=(100.0, 1.0)),
        _entry("b", 2, 0.60, wns_ns=(0.0, 1.0), detailed_route_wirelength_um=(200.0, 0.0)),
    ]
    text = describe_recommendation(entries)
    assert "**a**" in text
    assert "wirelength" in text
    assert "timing" not in text


def test_recommendation_reports_the_margin() -> None:
    entries = [
        _entry("a", 1, 0.90, detailed_route_wirelength_um=(100.0, 1.0)),
        _entry("b", 2, 0.60, detailed_route_wirelength_um=(200.0, 0.0)),
    ]
    assert "+0.3000" in describe_recommendation(entries)
    assert "vs b" in describe_recommendation(entries)


def test_single_candidate_says_there_is_nothing_to_compare() -> None:
    text = describe_recommendation([_entry("only", 1, 1.0, wns_ns=(0.0, 1.0))])
    assert "only completed configuration" in text


def test_no_candidates_is_handled() -> None:
    assert "No rankable" in describe_recommendation([])


def test_winner_leading_on_nothing_outright_is_stated_honestly() -> None:
    # `a` wins on the weighted total but is not best on any single metric.
    entries = [
        _entry("a", 1, 0.70, wns_ns=(0.0, 0.6), detailed_route_wirelength_um=(150.0, 0.6)),
        _entry("b", 2, 0.50, wns_ns=(-1.0, 0.0), detailed_route_wirelength_um=(100.0, 1.0)),
    ]
    assert "without leading outright" in describe_recommendation(entries)
