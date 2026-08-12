"""Experiment matrix expansion, id generation and config rendering."""

from __future__ import annotations

import pytest

from pdflow.config import ConfigError, DesignConfig
from pdflow.experiments import (
    Experiment,
    ExperimentMatrix,
    format_value,
    make_experiment_id,
    render_config_mk,
    slugify,
)

DESIGN = DesignConfig(
    platform="nangate45", name="gcd", base_config="./designs/nangate45/gcd/config.mk"
)


# --- value formatting ------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [(50, "50"), (0.6, "0.6"), (0.60, "0.6"), (0.85, "0.85"), ("", ""), (True, "1")],
)
def test_format_value(value, expected: str) -> None:
    assert format_value(value) == expected


def test_slug_is_filesystem_safe() -> None:
    assert slugify(0.85) == "0p85"
    assert slugify(-1) == "neg1"
    assert slugify(50) == "50"


# --- ids -------------------------------------------------------------------


def test_id_is_stable_regardless_of_key_order() -> None:
    a = make_experiment_id({"CORE_UTILIZATION": 60, "PLACE_DENSITY": 0.7})
    b = make_experiment_id({"PLACE_DENSITY": 0.7, "CORE_UTILIZATION": 60})
    assert a == b == "util60_dens0p7"


def test_id_falls_back_to_lowercased_name() -> None:
    assert make_experiment_id({"SOME_NEW_KNOB": 3}) == "somenewknob3"


def test_empty_variables_yield_default_id() -> None:
    assert make_experiment_id({}) == "default"


# --- matrix expansion ------------------------------------------------------


def test_product_expands_every_combination() -> None:
    matrix = ExperimentMatrix.from_dict(
        {"sweep": {"method": "product",
                   "axes": {"CORE_UTILIZATION": [50, 60], "PLACE_DENSITY": [0.7, 0.85]}}}
    )
    assert len(matrix) == 4
    assert {e.exp_id for e in matrix} == {
        "util50_dens0p7", "util50_dens0p85", "util60_dens0p7", "util60_dens0p85",
    }


def test_zip_pairs_axes_elementwise() -> None:
    matrix = ExperimentMatrix.from_dict(
        {"sweep": {"method": "zip",
                   "axes": {"CORE_UTILIZATION": [50, 60], "PLACE_DENSITY": [0.7, 0.85]}}}
    )
    assert len(matrix) == 2


def test_zip_rejects_mismatched_axis_lengths() -> None:
    with pytest.raises(ConfigError, match="equal-length"):
        ExperimentMatrix.from_dict(
            {"sweep": {"method": "zip",
                       "axes": {"A": [1, 2, 3], "B": [1]}}}
        )


def test_constants_apply_to_sweep_but_not_to_extra() -> None:
    # This is exactly what keeps `stock_defaults` genuinely stock while letting
    # the sweep clear PLACE_DENSITY_LB_ADDON.
    matrix = ExperimentMatrix.from_dict(
        {
            "sweep": {
                "constants": {"PLACE_DENSITY_LB_ADDON": ""},
                "axes": {"CORE_UTILIZATION": [50]},
            },
            "extra": [{"name": "stock_defaults", "variables": {}}],
        }
    )
    swept = matrix.get("util50")
    stock = matrix.get("stock_defaults")
    assert swept is not None and stock is not None
    assert swept.variables["PLACE_DENSITY_LB_ADDON"] == ""
    assert "PLACE_DENSITY_LB_ADDON" not in stock.variables


def test_constants_do_not_appear_in_the_id() -> None:
    matrix = ExperimentMatrix.from_dict(
        {"sweep": {"constants": {"X": 1}, "axes": {"CORE_UTILIZATION": [50]}}}
    )
    assert matrix.experiments[0].exp_id == "util50"


def test_defaults_apply_everywhere() -> None:
    matrix = ExperimentMatrix.from_dict(
        {
            "defaults": {"LEC_CHECK": 0},
            "sweep": {"axes": {"CORE_UTILIZATION": [50]}},
            "extra": [{"name": "ref", "variables": {}}],
        }
    )
    assert all(e.variables["LEC_CHECK"] == "0" for e in matrix)


def test_extra_only_matrix_is_valid() -> None:
    matrix = ExperimentMatrix.from_dict({"extra": [{"name": "only", "variables": {}}]})
    assert len(matrix) == 1


# --- malformed configs -----------------------------------------------------


def test_empty_matrix_is_rejected() -> None:
    with pytest.raises(ConfigError, match="empty"):
        ExperimentMatrix.from_dict({})


def test_duplicate_ids_are_rejected() -> None:
    with pytest.raises(ConfigError, match="duplicate"):
        ExperimentMatrix.from_dict(
            {
                "sweep": {"axes": {"CORE_UTILIZATION": [50]}},
                "extra": [{"name": "util50", "variables": {"CORE_UTILIZATION": 99}}],
            }
        )


@pytest.mark.parametrize(
    "bad",
    [
        {"sweep": {"axes": {"A": "not-a-list"}}},
        {"sweep": {"axes": {"A": []}}},
        {"sweep": {"axes": "not-a-mapping"}},
        {"sweep": {"method": "cartesian", "axes": {"A": [1]}}},
        {"sweep": {"constants": [1, 2], "axes": {"A": [1]}}},
        {"extra": [{"name": "x", "variables": "not-a-mapping"}]},
        {"extra": ["not-a-mapping"]},
    ],
)
def test_malformed_sweep_definitions_are_rejected(bad: dict) -> None:
    with pytest.raises(ConfigError):
        ExperimentMatrix.from_dict(bad)


def test_missing_file_reports_clearly(tmp_path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        ExperimentMatrix.load(tmp_path / "nope.yaml")


def test_invalid_yaml_is_rejected(tmp_path) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text("sweep: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid YAML"):
        ExperimentMatrix.load(path)


# --- selection -------------------------------------------------------------


def test_select_filters_and_rejects_unknown_ids() -> None:
    matrix = ExperimentMatrix.from_dict(
        {"sweep": {"axes": {"CORE_UTILIZATION": [50, 60]}}}
    )
    assert len(matrix.select(["util50"])) == 1
    assert len(matrix.select(None)) == 2
    with pytest.raises(ConfigError, match="unknown experiment id"):
        matrix.select(["does_not_exist"])


# --- generated config ------------------------------------------------------


def test_generated_config_overrides_after_the_include() -> None:
    experiment = Experiment("util60", {"CORE_UTILIZATION": "60"})
    text = render_config_mk(experiment, DESIGN, {"LEC_CHECK": "0"})

    include_at = text.index("include ./designs/nangate45/gcd/config.mk")
    override_at = text.index("export CORE_UTILIZATION")
    # The stock config assigns some variables with `=`, so ours must come later.
    assert override_at > include_at


def test_generated_config_pins_design_dir_and_avoids_flow_home() -> None:
    text = render_config_mk(Experiment("x", {}), DESIGN, None)
    assert "export DESIGN_DIR = designs/nangate45/gcd" in text
    # $(FLOW_HOME) is undefined at the point ORFS includes DESIGN_CONFIG.
    assert "FLOW_HOME" not in text.replace("$(FLOW_HOME) is NOT", "")


def test_generated_config_merges_common_variables() -> None:
    text = render_config_mk(
        Experiment("x", {"CORE_UTILIZATION": "70"}), DESIGN, {"LEC_CHECK": "0"}
    )
    assert "export CORE_UTILIZATION" in text
    assert "export LEC_CHECK" in text


def test_experiment_variables_win_over_common_variables() -> None:
    text = render_config_mk(
        Experiment("x", {"LEC_CHECK": "1"}), DESIGN, {"LEC_CHECK": "0"}
    )
    assert "= 1" in text
    assert text.count("LEC_CHECK") == 1


def test_empty_value_renders_as_a_cleared_variable() -> None:
    text = render_config_mk(
        Experiment("x", {"PLACE_DENSITY_LB_ADDON": ""}), DESIGN, None
    )
    line = next(l for l in text.splitlines() if "PLACE_DENSITY_LB_ADDON" in l)
    assert line.rstrip().endswith("=")


def test_config_written_to_disk(tmp_path) -> None:
    from pdflow.experiments import write_config_mk

    path = write_config_mk(Experiment("util50", {"CORE_UTILIZATION": "50"}), DESIGN, tmp_path)
    assert path.name == "util50.mk"
    assert "CORE_UTILIZATION" in path.read_text(encoding="utf-8")
