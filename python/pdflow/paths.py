"""Locations of ORFS outputs for a given experiment.

ORFS derives every output directory from ``WORK_HOME``, ``PLATFORM``,
``DESIGN_NICKNAME`` and ``FLOW_VARIANT`` (see ``flow/scripts/variables.mk``)::

    <WORK_HOME>/logs/<platform>/<design>/<variant>/
    <WORK_HOME>/reports/<platform>/<design>/<variant>/
    <WORK_HOME>/results/<platform>/<design>/<variant>/
    <WORK_HOME>/objects/<platform>/<design>/<variant>/

Using ``FLOW_VARIANT`` as the experiment id is what keeps concurrent experiments
from overwriting each other -- it is ORFS's own isolation mechanism rather than
something bolted on afterwards.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .config import FlowConfig


@dataclass(frozen=True)
class VariantPaths:
    """Every ORFS directory and key artifact for one experiment."""

    logs: Path
    reports: Path
    results: Path
    objects: Path

    # -- key artifacts --------------------------------------------------------

    @property
    def finish_report(self) -> Path:
        """OpenSTA sign-off report: WNS, TNS, violations, power."""
        return self.reports / "6_finish.rpt"

    @property
    def global_place_log(self) -> Path:
        """Global placement: records requested vs. effective placement density."""
        return self.logs / "3_3_place_gp.log"

    @property
    def global_route_log(self) -> Path:
        return self.logs / "5_1_grt.log"

    @property
    def detailed_route_log(self) -> Path:
        return self.logs / "5_2_route.log"

    @property
    def final_report_log(self) -> Path:
        """Log of the final reporting stage; carries the final design area line."""
        return self.logs / "6_report.log"

    @property
    def drc_report(self) -> Path:
        """Detailed-route DRC violations. An empty file means a clean route."""
        return self.reports / "5_route_drc.rpt"

    @property
    def final_def(self) -> Path:
        """Placed and routed design with physical coordinates."""
        return self.results / "6_final.def"

    @property
    def final_netlist(self) -> Path:
        """Post-route gate-level Verilog netlist."""
        return self.results / "6_final.v"

    @property
    def synth_netlist(self) -> Path:
        """Post-synthesis gate-level Verilog netlist."""
        return self.results / "1_2_yosys.v"

    @property
    def final_gds(self) -> Path:
        return self.results / "6_final.gds"

    @property
    def final_spef(self) -> Path:
        """Extracted parasitics used by static timing analysis."""
        return self.results / "6_final.spef"

    @property
    def final_odb(self) -> Path:
        """OpenROAD database -- this is what the OpenROAD GUI opens."""
        return self.results / "6_final.odb"

    def stage_logs(self) -> list[Path]:
        """All per-stage logs, sorted so stage order is preserved."""
        if not self.logs.is_dir():
            return []
        return sorted(self.logs.glob("*.log"))

    def flow_completed(self) -> bool:
        """True when the run reached final GDSII."""
        return self.final_gds.is_file() and self.final_gds.stat().st_size > 0


def variant_paths(config: FlowConfig, variant: str) -> VariantPaths:
    """Build the :class:`VariantPaths` for one experiment id."""
    work = config.paths.work_home
    platform = config.design.platform
    design = config.design.name
    suffix = Path(platform) / design / variant
    return VariantPaths(
        logs=work / "logs" / suffix,
        reports=work / "reports" / suffix,
        results=work / "results" / suffix,
        objects=work / "objects" / suffix,
    )


def run_record_dir(config: FlowConfig, variant: str) -> Path:
    """Where this project (not ORFS) stores its own bookkeeping for a run."""
    return config.paths.analysis_dir / "runs" / variant
