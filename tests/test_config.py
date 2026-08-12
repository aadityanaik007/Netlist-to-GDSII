"""Configuration loading and validation."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from pdflow.config import ConfigError, FlowConfig
from pdflow.paths import run_record_dir, variant_paths


def _write(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "flow.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_loads_a_valid_config(flow_config) -> None:
    assert flow_config.design.name == "gcd"
    assert flow_config.design.platform == "nangate45"
    assert flow_config.execution.mode == "docker"
    assert flow_config.execution.docker.image == "openroad/orfs:latest"
    assert flow_config.flow.timeout_seconds == 60


def test_relative_paths_resolve_against_the_repo_root(flow_config, tmp_path) -> None:
    assert flow_config.paths.work_home == tmp_path / "results" / "orfs"
    assert flow_config.paths.analysis_dir.is_absolute()


def test_common_variables_are_stringified(flow_config) -> None:
    # YAML parses `LEC_CHECK: 0` as an int; Make needs a string.
    assert flow_config.flow.common_variables == {"LEC_CHECK": "0"}


def test_design_dir_is_derived_from_the_base_config(flow_config) -> None:
    # Must use forward slashes even when loaded on Windows -- it is a container path.
    assert flow_config.design.design_dir == "designs/nangate45/gcd"


def test_flow_dir_follows_the_execution_mode(flow_config) -> None:
    assert flow_config.flow_dir == "/OpenROAD-flow-scripts/flow"


def test_missing_file_is_reported_clearly(tmp_path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        FlowConfig.load(tmp_path / "absent.yaml")


def test_empty_file_is_rejected(tmp_path) -> None:
    path = tmp_path / "flow.yaml"
    path.write_text("", encoding="utf-8")
    with pytest.raises(ConfigError, match="empty"):
        FlowConfig.load(path)


def test_invalid_yaml_is_rejected(tmp_path) -> None:
    path = tmp_path / "flow.yaml"
    path.write_text("design: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid YAML"):
        FlowConfig.load(path)


def test_missing_design_section_is_rejected(tmp_path) -> None:
    with pytest.raises(ConfigError, match="design"):
        FlowConfig.load(_write(tmp_path, {"execution": {"mode": "docker"}}))


@pytest.mark.parametrize("missing", ["platform", "name", "base_config"])
def test_incomplete_design_section_is_rejected(tmp_path, missing: str) -> None:
    design = {
        "platform": "nangate45",
        "name": "gcd",
        "base_config": "./designs/nangate45/gcd/config.mk",
    }
    del design[missing]
    with pytest.raises(ConfigError, match=missing):
        FlowConfig.load(_write(tmp_path, {"design": design}))


def test_unknown_execution_mode_is_rejected(tmp_path, flow_config_dict) -> None:
    flow_config_dict["execution"]["mode"] = "kubernetes"
    with pytest.raises(ConfigError, match="docker.*native"):
        FlowConfig.load(_write(tmp_path, flow_config_dict))


def test_non_mapping_common_variables_is_rejected(tmp_path, flow_config_dict) -> None:
    flow_config_dict["flow"]["common_variables"] = ["LEC_CHECK=0"]
    with pytest.raises(ConfigError, match="mapping"):
        FlowConfig.load(_write(tmp_path, flow_config_dict))


def test_defaults_fill_in_for_optional_sections(tmp_path) -> None:
    config = FlowConfig.load(
        _write(
            tmp_path,
            {
                "design": {
                    "platform": "nangate45",
                    "name": "gcd",
                    "base_config": "./designs/nangate45/gcd/config.mk",
                }
            },
        ),
        repo_root=tmp_path,
    )
    assert config.execution.mode == "docker"
    assert config.flow.target == "all"
    assert config.paths.work_home == tmp_path / "results" / "orfs"


# --- ORFS directory layout -------------------------------------------------


def test_variant_paths_follow_the_orfs_layout(flow_config) -> None:
    paths = variant_paths(flow_config, "util50")
    work = flow_config.paths.work_home
    assert paths.logs == work / "logs" / "nangate45" / "gcd" / "util50"
    assert paths.results == work / "results" / "nangate45" / "gcd" / "util50"
    assert paths.finish_report.name == "6_finish.rpt"
    assert paths.final_def.name == "6_final.def"
    assert paths.final_odb.name == "6_final.odb"


def test_two_variants_never_share_a_directory(flow_config) -> None:
    a = variant_paths(flow_config, "util50")
    b = variant_paths(flow_config, "util60")
    assert a.results != b.results
    assert a.logs != b.logs
    assert run_record_dir(flow_config, "util50") != run_record_dir(flow_config, "util60")


def test_flow_completed_requires_a_non_empty_gds(flow_config) -> None:
    paths = variant_paths(flow_config, "v")
    paths.results.mkdir(parents=True)
    assert not paths.flow_completed()

    paths.final_gds.write_text("", encoding="utf-8")
    assert not paths.flow_completed()  # present but empty is not success

    paths.final_gds.write_text("payload", encoding="utf-8")
    assert paths.flow_completed()


def test_stage_logs_are_sorted_and_tolerate_a_missing_directory(flow_config) -> None:
    paths = variant_paths(flow_config, "v")
    assert paths.stage_logs() == []

    paths.logs.mkdir(parents=True)
    for name in ("5_2_route.log", "1_synth.log", "3_3_place_gp.log"):
        (paths.logs / name).write_text("", encoding="utf-8")
    assert [p.name for p in paths.stage_logs()] == [
        "1_synth.log",
        "3_3_place_gp.log",
        "5_2_route.log",
    ]
