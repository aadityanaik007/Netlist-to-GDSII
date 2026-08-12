"""SDC generation for the target-clock-period parameter."""

from __future__ import annotations

import pytest

from pdflow.experiments import DERIVED_PARAMETERS, Experiment, ExperimentMatrix, render_config_mk
from pdflow.config import DesignConfig
from pdflow.sdc import SdcError, read_clock_period, substitute_clock_period, write_experiment_sdc

BASE_SDC = """\
current_design gcd

set clk_name core_clock
set clk_port_name clk
set clk_period 0.46
set clk_io_pct 0.2

create_clock -name $clk_name -period $clk_period [get_ports $clk_port_name]
set_input_delay [expr $clk_period * $clk_io_pct] -clock $clk_io_name $non_clock_inputs
"""

DESIGN = DesignConfig(
    platform="nangate45", name="gcd", base_config="./designs/nangate45/gcd/config.mk"
)


def test_substitutes_the_clock_period() -> None:
    out = substitute_clock_period(BASE_SDC, 0.35)
    assert "set clk_period 0.35" in out
    assert "0.46" not in out


def test_everything_derived_from_the_period_follows() -> None:
    # The input/output delays are `expr $clk_period * ...`, so they rescale on
    # their own. This asserts we did not accidentally hardcode them.
    out = substitute_clock_period(BASE_SDC, 0.35)
    assert "expr $clk_period * $clk_io_pct" in out
    assert "-period $clk_period" in out


@pytest.mark.parametrize("period", [0.3, 1.0, 12.5, 0.001])
def test_round_trips_through_the_reader(period: float) -> None:
    out = substitute_clock_period(BASE_SDC, period)
    assert read_clock_period(out) == pytest.approx(period)


def test_formats_without_scientific_notation() -> None:
    # `%g` on a small value could produce 1e-04, which Tcl would misread.
    out = substitute_clock_period(BASE_SDC, 0.4)
    assert "set clk_period 0.4" in out
    assert "e-" not in out


def test_tolerates_unusual_whitespace() -> None:
    text = "  set   clk_period    0.46  \n"
    assert "0.35" in substitute_clock_period(text, 0.35)


def test_missing_clock_period_raises_rather_than_silently_doing_nothing() -> None:
    # This is the whole point: a sweep axis that silently does nothing is worse
    # than no axis at all (see BUILD_JOURNAL Step 7).
    with pytest.raises(SdcError, match="no 'set clk_period"):
        substitute_clock_period("current_design gcd\ncreate_clock -period 0.46\n", 0.35)


@pytest.mark.parametrize("period", [0.0, -1.0])
def test_rejects_a_non_positive_period(period: float) -> None:
    with pytest.raises(SdcError, match="must be positive"):
        substitute_clock_period(BASE_SDC, period)


def test_read_clock_period_returns_none_when_absent() -> None:
    assert read_clock_period("no constraints here") is None


def test_written_sdc_is_labelled_as_generated(tmp_path, flow_config) -> None:
    cache = tmp_path / "sdc"
    cache.mkdir()
    (cache / f"_base_{flow_config.design.platform}_{flow_config.design.name}.sdc").write_text(
        BASE_SDC, encoding="utf-8"
    )
    path = write_experiment_sdc(flow_config, "clk0p35", 0.35, cache)

    text = path.read_text(encoding="utf-8")
    assert path.name == "clk0p35.sdc"
    assert "GENERATED FILE" in text
    assert "set clk_period 0.35" in text
    assert read_clock_period(text) == pytest.approx(0.35)


# --- integration with the experiment model ---------------------------------


def test_clock_period_is_a_derived_parameter() -> None:
    assert "CLOCK_PERIOD_NS" in DERIVED_PARAMETERS


def test_derived_parameters_are_kept_out_of_config_mk() -> None:
    experiment = Experiment("clk0p35", {"CLOCK_PERIOD_NS": "0.35", "CORE_UTILIZATION": "50"})
    text = render_config_mk(experiment, DESIGN, None, {"SDC_FILE": "/configs/sdc/clk0p35.sdc"})

    # CLOCK_PERIOD_NS is not an ORFS variable; emitting it would be silently ignored.
    assert "CLOCK_PERIOD_NS" not in text
    assert "export CORE_UTILIZATION" in text
    assert "export SDC_FILE" in text


def test_experiment_exposes_the_requested_period() -> None:
    assert Experiment("x", {"CLOCK_PERIOD_NS": "0.35"}).clock_period_ns() == pytest.approx(0.35)
    assert Experiment("x", {}).clock_period_ns() is None
    assert Experiment("x", {"CLOCK_PERIOD_NS": ""}).clock_period_ns() is None
    assert Experiment("x", {"CLOCK_PERIOD_NS": "fast"}).clock_period_ns() is None


def test_orfs_variables_excludes_only_derived_ones() -> None:
    experiment = Experiment(
        "x", {"CLOCK_PERIOD_NS": "0.35", "CORE_UTILIZATION": "50", "PLACE_DENSITY": "0.85"}
    )
    assert experiment.orfs_variables() == {"CORE_UTILIZATION": "50", "PLACE_DENSITY": "0.85"}


def test_clock_period_appears_in_the_experiment_id() -> None:
    matrix = ExperimentMatrix.from_dict(
        {"sweep": {"axes": {"CLOCK_PERIOD_NS": [0.35, 0.40]}}}
    )
    assert {e.exp_id for e in matrix} == {"clk0p35", "clk0p4"}


def test_runner_translates_the_period_into_sdc_file(flow_config, tmp_path) -> None:
    from pdflow.runner import ExperimentRunner

    # Pre-seed the base SDC cache so no container is needed.
    cache = flow_config.paths.generated_configs / "sdc"
    cache.mkdir(parents=True)
    (cache / f"_base_{flow_config.design.platform}_{flow_config.design.name}.sdc").write_text(
        BASE_SDC, encoding="utf-8"
    )

    runner = ExperimentRunner(flow_config)
    experiment = Experiment("clk0p35", {"CLOCK_PERIOD_NS": "0.35"})

    extra = runner.resolve_derived_parameters(experiment)
    assert extra["SDC_FILE"] == "/configs/sdc/clk0p35.sdc"
    assert (cache / "clk0p35.sdc").is_file()


def test_dry_run_resolution_writes_nothing(flow_config) -> None:
    from pdflow.runner import ExperimentRunner

    runner = ExperimentRunner(flow_config)
    experiment = Experiment("clk0p35", {"CLOCK_PERIOD_NS": "0.35"})

    extra = runner.resolve_derived_parameters(experiment, write_files=False)
    # Same variable a real run would use, but no side effects on disk.
    assert extra["SDC_FILE"] == "/configs/sdc/clk0p35.sdc"
    assert not (flow_config.paths.generated_configs / "sdc" / "clk0p35.sdc").exists()


def test_experiments_without_a_period_need_no_sdc(flow_config) -> None:
    from pdflow.runner import ExperimentRunner

    runner = ExperimentRunner(flow_config)
    assert runner.resolve_derived_parameters(Experiment("util50", {"CORE_UTILIZATION": "50"})) == {}
