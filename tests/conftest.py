"""Shared fixtures.

The report snippets below are abbreviated but format-faithful excerpts of real
OpenROAD / OpenSTA output, so the parser tests exercise the same shapes the
production parsers meet -- without needing a multi-minute physical-design run.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

FINISH_RPT = """\
==========================================================================
finish report_tns
--------------------------------------------------------------------------
tns max -12.50

==========================================================================
finish report_wns
--------------------------------------------------------------------------
wns max -0.25

==========================================================================
finish report_worst_slack
--------------------------------------------------------------------------
worst slack max -0.25

==========================================================================
finish report_clock_min_period
--------------------------------------------------------------------------
core_clock period_min = 0.44 fmax = 2252.30
vclk_core_clock period_min = 0.00 fmax = inf

==========================================================================
finish setup_violation_count
--------------------------------------------------------------------------
setup violation count 3

==========================================================================
finish hold_violation_count
--------------------------------------------------------------------------
hold violation count 0

==========================================================================
finish max_slew_violation_count
--------------------------------------------------------------------------
max slew violation count 1

==========================================================================
finish max_fanout_violation_count
--------------------------------------------------------------------------
max fanout violation count 0

==========================================================================
finish max_cap_violation_count
--------------------------------------------------------------------------
max cap violation count 0

==========================================================================
finish report_power
--------------------------------------------------------------------------
Group                  Internal  Switching    Leakage      Total
                          Power      Power      Power      Power (Watts)
----------------------------------------------------------------
Sequential             4.81e-04   1.25e-04   2.76e-06   6.09e-04  24.8%
Combinational          7.20e-04   8.21e-04   1.28e-05   1.55e-03  63.3%
Clock                  1.28e-04   1.63e-04   1.93e-07   2.91e-04  11.9%
Macro                  0.00e+00   0.00e+00   0.00e+00   0.00e+00   0.0%
Pad                    0.00e+00   0.00e+00   0.00e+00   0.00e+00   0.0%
----------------------------------------------------------------
Total                  1.33e-03   1.11e-03   1.58e-05   2.45e-03 100.0%
                          54.2%      45.2%       0.6%
"""

GRT_LOG = """\
[INFO GRT-0096] Final congestion report:
Layer         Resource        Demand        Usage (%)    Max H / Max V / Total Congestion
---------------------------------------------------------------------------------------
metal1               0             0            0.00%             0 /  0 /  0
metal2             935           552           59.04%             0 /  0 /  0
metal3            1353           586           43.31%             2 /  1 /  3
---------------------------------------------------------------------------------------
Total             6107          1326           21.71%             2 /  1 /  3

[INFO GRT-0018] Total wirelength: 6421 um
[INFO GRT-0014] Routed nets: 617
Elapsed time: 0:05.40[h:]min:sec. CPU time: user 26.64 sys 1.55 (521%). Peak memory: 298012KB.
"""

# The detailed router iterates; only the final numbers count.
DRT_LOG = """\
[INFO DRT-0199]   Number of violations = 59.
Total wire length = 3679 um.
[INFO DRT-0199]   Number of violations = 20.
Total wire length = 3619 um.
[INFO DRT-0199]   Number of violations = 0.
Total wire length = 3625 um.
Total wire length on LAYER metal1 = 0 um.
Total wire length on LAYER metal2 = 1628 um.
Total wire length on LAYER metal3 = 1674 um.
Total wire length on LAYER metal4 = 269 um.
[INFO ANT-0002] Found 0 net violations.
[INFO ANT-0001] Found 0 pin violations.
Design area 683 um^2 63% utilization.
Elapsed time: 0:32.15[h:]min:sec. CPU time: user 35.79 sys 14.18 (155%). Peak memory: 976464KB.
"""

GPL_LOG = """\
global_placement -density 0.7 -pad_left 0 -pad_right 0 -routability_driven
[WARNING GPL-0302] Target density 0.7000 is too low for the available free area.
Automatically adjusting to uniform density 0.8700.
[INFO GPL-0023] Placement target density:       0.8700
Elapsed time: 0:02.54[h:]min:sec. CPU time: user 9.80 sys 0.51 (405%). Peak memory: 292464KB.
"""

REPORT_LOG = """\
Design area 683 um^2 63% utilization.
Elapsed time: 0:04.92[h:]min:sec. CPU time: user 3.26 sys 0.39 (74%). Peak memory: 186892KB.
"""


@pytest.fixture
def finish_report() -> str:
    return FINISH_RPT


@pytest.fixture
def grt_log() -> str:
    return GRT_LOG


@pytest.fixture
def drt_log() -> str:
    return DRT_LOG


@pytest.fixture
def gpl_log() -> str:
    return GPL_LOG


@pytest.fixture
def flow_config_dict() -> dict:
    return {
        "execution": {
            "mode": "docker",
            "docker": {
                "image": "openroad/orfs:latest",
                "orfs_root": "/OpenROAD-flow-scripts",
                "work_mount": "/work",
            },
        },
        "design": {
            "platform": "nangate45",
            "name": "gcd",
            "base_config": "./designs/nangate45/gcd/config.mk",
        },
        "paths": {
            "work_home": "results/orfs",
            "analysis_dir": "results/analysis",
            "generated_configs": "configs/generated",
            "dashboard_dir": "results/dashboard",
        },
        "flow": {"common_variables": {"LEC_CHECK": 0}, "timeout_seconds": 60},
    }


@pytest.fixture
def flow_config(tmp_path: Path, flow_config_dict: dict):
    """A FlowConfig rooted at a temp directory, so tests never touch real results."""
    from pdflow.config import FlowConfig

    path = tmp_path / "flow.yaml"
    path.write_text(yaml.safe_dump(flow_config_dict), encoding="utf-8")
    return FlowConfig.load(path, repo_root=tmp_path)


def write_variant_logs(
    work_home: Path,
    variant: str,
    *,
    platform: str = "nangate45",
    design: str = "gcd",
    with_gds: bool = True,
) -> None:
    """Materialise a fake but format-faithful ORFS output tree for one variant.

    This is what lets the orchestration integration tests run in milliseconds
    instead of re-running OpenROAD.
    """
    suffix = Path(platform) / design / variant
    logs = work_home / "logs" / suffix
    reports = work_home / "reports" / suffix
    results = work_home / "results" / suffix
    for directory in (logs, reports, results):
        directory.mkdir(parents=True, exist_ok=True)

    (reports / "6_finish.rpt").write_text(FINISH_RPT, encoding="utf-8")
    (logs / "5_1_grt.log").write_text(GRT_LOG, encoding="utf-8")
    (logs / "5_2_route.log").write_text(DRT_LOG, encoding="utf-8")
    (logs / "3_3_place_gp.log").write_text(GPL_LOG, encoding="utf-8")
    (logs / "6_report.log").write_text(REPORT_LOG, encoding="utf-8")
    (reports / "5_route_drc.rpt").write_text("", encoding="utf-8")
    if with_gds:
        (results / "6_final.gds").write_text("fake gds payload", encoding="utf-8")
