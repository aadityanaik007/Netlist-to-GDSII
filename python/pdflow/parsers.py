"""Parsers for OpenROAD / OpenSTA reports and logs.

Every function here is **pure**: it takes report *text* and returns data. Nothing
touches the filesystem, so the whole module is unit-testable against small
fixtures without running a multi-minute physical-design flow.

No metric value is ever hardcoded or guessed -- each one is extracted from a file
OpenROAD actually generated. When a value is absent (a stage was skipped, a run
died early), the parser returns ``None`` rather than inventing a default, and the
downstream validator reports it as missing.

Report formats handled
----------------------
``reports/<...>/6_finish.rpt``   OpenSTA sign-off report, ``====``-delimited sections
``logs/<...>/5_1_grt.log``       global route: wirelength, routed nets, congestion
``logs/<...>/5_2_route.log``     detailed route: wirelength per layer, DRC violations
``logs/<...>/*.log``             per-stage ``Elapsed time:`` / ``Peak memory:`` trailer
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Iterable, Mapping

logger = logging.getLogger(__name__)

# A run of '=' characters delimits sections of an ORFS/OpenSTA report.
_SECTION_RULE = re.compile(r"^=+\s*$")
_DASH_RULE = re.compile(r"^-+\s*$")

_NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_TRAILING_NUMBER = re.compile(rf"({_NUMBER})\s*$")


def to_float(text: str | None) -> float | None:
    """Parse a float, tolerating OpenSTA's ``INF``/``inf`` and empty strings."""
    if text is None:
        return None
    cleaned = text.strip()
    if not cleaned:
        return None
    if cleaned.lower().lstrip("+-") in {"inf", "infinity"}:
        return float("-inf") if cleaned.startswith("-") else float("inf")
    try:
        return float(cleaned)
    except ValueError:
        return None


def _trailing_number(line: str) -> float | None:
    """Extract the last numeric token on a line.

    OpenSTA emits many metrics as ``<prose> <value>`` (e.g. ``tns max 0.00``,
    ``setup violation count 0``). Anchoring on the trailing number keeps the
    parser working if the prose is reworded, which it occasionally is between
    OpenROAD releases.
    """
    match = _TRAILING_NUMBER.search(line.strip())
    return to_float(match.group(1)) if match else None


# ---------------------------------------------------------------------------
# 6_finish.rpt -- the OpenSTA sign-off report
# ---------------------------------------------------------------------------


def split_report_sections(text: str) -> dict[str, list[str]]:
    """Split an ORFS ``*_finish.rpt`` into ``section name -> body lines``.

    The file looks like::

        ==========================================================================
        finish report_tns
        --------------------------------------------------------------------------
        tns max 0.00

    The leading stage word (``finish``) is stripped so callers key off
    ``report_tns`` regardless of which stage produced the report.
    """
    sections: dict[str, list[str]] = {}
    lines = text.splitlines()
    index = 0
    total = len(lines)

    while index < total:
        if not _SECTION_RULE.match(lines[index]):
            index += 1
            continue

        index += 1
        if index >= total:
            break
        header = lines[index].strip()
        index += 1
        # An optional '-----' rule follows the header.
        if index < total and _DASH_RULE.match(lines[index]):
            index += 1

        body: list[str] = []
        while index < total and not _SECTION_RULE.match(lines[index]):
            body.append(lines[index])
            index += 1

        # "finish report_tns" -> "report_tns"; keep the full name too.
        parts = header.split(None, 1)
        key = parts[1].strip() if len(parts) == 2 else header
        # Later duplicates win only if the earlier one was empty, so a populated
        # section is never overwritten by a blank repeat.
        stripped = [b for b in body if b.strip()]
        if key not in sections or (stripped and not sections[key]):
            sections[key] = stripped

    return sections


def parse_power_table(body: Iterable[str]) -> dict[str, float]:
    """Parse OpenSTA's ``report_power`` table.

    The ``Total`` row carries the design-level numbers::

        Group                  Internal  Switching    Leakage      Total
        ----------------------------------------------------------------
        Total                  1.33e-03   1.11e-03   1.58e-05   2.45e-03 100.0%
    """
    out: dict[str, float] = {}
    for line in body:
        tokens = line.split()
        if len(tokens) < 5:
            continue
        group = tokens[0].lower()
        if group not in {"total", "sequential", "combinational", "clock"}:
            continue
        values = [to_float(t) for t in tokens[1:5]]
        if any(v is None for v in values):
            continue
        internal, switching, leakage, total = values  # type: ignore[misc]
        if group == "total":
            out["power_internal_w"] = internal
            out["power_switching_w"] = switching
            out["power_leakage_w"] = leakage
            out["power_total_w"] = total
        else:
            out[f"power_{group}_w"] = total
    return out


def parse_clock_min_period(body: Iterable[str]) -> dict[str, float]:
    """Parse ``report_clock_min_period``: ``core_clock period_min = 0.44 fmax = 2252.30``.

    Virtual clocks (``vclk_*``) report ``fmax = inf`` and are skipped -- they are
    an STA construct, not a real clock that constrains the design.
    """
    out: dict[str, float] = {}
    for line in body:
        match = re.search(
            rf"(\S+)\s+period_min\s*=\s*({_NUMBER})\s+fmax\s*=\s*(\S+)", line
        )
        if not match:
            continue
        clock_name, period, fmax = match.groups()
        if clock_name.startswith("vclk"):
            continue
        period_value = to_float(period)
        fmax_value = to_float(fmax)
        if period_value is not None:
            out["clock_period_min_ns"] = period_value
        if fmax_value is not None and fmax_value != float("inf"):
            out["fmax_mhz"] = fmax_value
    return out


#: ``section name -> output metric name`` for sections whose body is a single
#: ``<prose> <number>`` line. Adding a metric is a one-line change.
_SCALAR_SECTIONS: dict[str, str] = {
    "report_wns": "wns_ns",
    "report_tns": "tns_ns",
    "report_worst_slack": "worst_slack_ns",
    "setup_violation_count": "setup_violations",
    "hold_violation_count": "hold_violations",
    "max_slew_violation_count": "max_slew_violations",
    "max_fanout_violation_count": "max_fanout_violations",
    "max_cap_violation_count": "max_cap_violations",
    "critical path delay": "critical_path_delay_ns",
    "critical path slack": "critical_path_slack_ns",
}

#: Metrics that are logically integers even though they parse as floats.
_INTEGER_METRICS = frozenset(
    {
        "setup_violations",
        "hold_violations",
        "max_slew_violations",
        "max_fanout_violations",
        "max_cap_violations",
        "drc_violations",
        "antenna_net_violations",
        "antenna_pin_violations",
        "routed_nets",
    }
)


def parse_finish_report(text: str) -> dict[str, float]:
    """Extract every sign-off metric from a ``*_finish.rpt``."""
    sections = split_report_sections(text)
    metrics: dict[str, float] = {}

    for section, metric_name in _SCALAR_SECTIONS.items():
        body = sections.get(section)
        if not body:
            continue
        value = _trailing_number(body[0])
        if value is not None:
            metrics[metric_name] = value

    if "report_power" in sections:
        metrics.update(parse_power_table(sections["report_power"]))
    if "report_clock_min_period" in sections:
        metrics.update(parse_clock_min_period(sections["report_clock_min_period"]))

    for name in _INTEGER_METRICS & metrics.keys():
        metrics[name] = int(metrics[name])
    return metrics


# ---------------------------------------------------------------------------
# Stage logs
# ---------------------------------------------------------------------------

_DESIGN_AREA = re.compile(
    rf"Design area\s+({_NUMBER})\s*um\^2\s+({_NUMBER})\s*%\s*utilization", re.IGNORECASE
)


def parse_design_area(text: str) -> dict[str, float]:
    """Parse ``Design area 683 um^2 63% utilization.``

    OpenROAD prints this after several stages; the *last* occurrence reflects the
    final design, so later matches overwrite earlier ones.
    """
    out: dict[str, float] = {}
    for match in _DESIGN_AREA.finditer(text):
        area = to_float(match.group(1))
        util = to_float(match.group(2))
        if area is not None:
            out["design_area_um2"] = area
        if util is not None:
            out["achieved_utilization_pct"] = util
    return out


def parse_congestion_table(text: str) -> dict[str, float]:
    """Parse the GRT ``Final congestion report`` table.

    ::

        Layer         Resource        Demand        Usage (%)    Max H / Max V / Total Congestion
        metal2             935           552           59.04%             0 /  0 /  0
        Total             6107          1326           21.71%             0 /  0 /  0

    ``Usage`` is how much of the available routing track supply the router
    consumed. ``Max H / Max V / Total`` are *overflow* counts: how many routing
    tiles demanded more tracks than physically exist. Overflow > 0 means the
    design is congested and detailed routing will struggle.
    """
    out: dict[str, float] = {}
    marker = text.rfind("Final congestion report")
    if marker < 0:
        return out

    peak_layer_usage = 0.0
    saw_layer = False
    for line in text[marker:].splitlines():
        tokens = line.split()
        if len(tokens) < 4 or "%" not in line:
            continue
        usage = to_float(tokens[3].rstrip("%"))
        if usage is None:
            continue
        overflow = re.search(r"(\d+)\s*/\s*(\d+)\s*/\s*(\d+)\s*$", line.strip())

        if tokens[0].lower() == "total":
            out["congestion_total_usage_pct"] = usage
            resource = to_float(tokens[1])
            demand = to_float(tokens[2])
            if resource is not None:
                out["routing_resource"] = resource
            if demand is not None:
                out["routing_demand"] = demand
            if overflow:
                out["congestion_overflow_h"] = int(overflow.group(1))
                out["congestion_overflow_v"] = int(overflow.group(2))
                out["congestion_overflow_total"] = int(overflow.group(3))
            break

        if tokens[0].lower().startswith(("metal", "li", "met", "m")):
            saw_layer = True
            peak_layer_usage = max(peak_layer_usage, usage)

    if saw_layer:
        out["congestion_peak_layer_usage_pct"] = peak_layer_usage
    return out


_GPL_REQUESTED = re.compile(rf"global_placement\b[^\n]*?-density\s+({_NUMBER})")
_GPL_EFFECTIVE = re.compile(rf"GPL-0023\]\s*Placement target density:\s*({_NUMBER})")
_GPL_CLAMPED = re.compile(
    rf"GPL-0302\]\s*Target density\s+({_NUMBER})\s+is too low", re.IGNORECASE
)


def parse_global_place_log(text: str) -> dict[str, float]:
    """Requested vs. actually-used placement density from ``3_3_place_gp.log``.

    OpenROAD will silently raise a requested density that the design cannot
    physically achieve::

        [WARNING GPL-0302] Target density 0.7000 is too low for the available
        free area. Automatically adjusting to uniform density 0.8700.

    Recording both numbers matters: without the effective value, two experiments
    that were clamped to the same density look like independent data points when
    they are in fact the identical placement.
    """
    out: dict[str, float] = {}

    requested = _GPL_REQUESTED.findall(text)
    if requested:
        value = to_float(requested[-1])
        if value is not None:
            out["place_density_requested"] = value

    effective = _GPL_EFFECTIVE.findall(text)
    if effective:
        value = to_float(effective[-1])
        if value is not None:
            out["place_density_effective"] = value

    out["place_density_clamped"] = 1 if _GPL_CLAMPED.search(text) else 0
    return out


_GRT_WIRELENGTH = re.compile(rf"GRT-0018\]\s*Total wirelength:\s*({_NUMBER})")
_GRT_ROUTED_NETS = re.compile(rf"GRT-0014\]\s*Routed nets:\s*({_NUMBER})")


def parse_global_route_log(text: str) -> dict[str, float]:
    """Wirelength, routed net count, and congestion from ``5_1_grt.log``."""
    out: dict[str, float] = {}
    matches = _GRT_WIRELENGTH.findall(text)
    if matches:
        value = to_float(matches[-1])
        if value is not None:
            out["global_route_wirelength_um"] = value
    nets = _GRT_ROUTED_NETS.findall(text)
    if nets:
        value = to_float(nets[-1])
        if value is not None:
            out["routed_nets"] = int(value)
    out.update(parse_congestion_table(text))
    return out


_DRT_TOTAL_WL = re.compile(rf"^\s*Total wire length\s*=\s*({_NUMBER})\s*um", re.MULTILINE)
_DRT_LAYER_WL = re.compile(
    rf"^\s*Total wire length on LAYER\s+(\S+)\s*=\s*({_NUMBER})\s*um", re.MULTILINE
)
_DRT_VIOLATIONS = re.compile(rf"DRT-0199\]\s*Number of violations\s*=\s*({_NUMBER})")
_ANT_NET = re.compile(rf"ANT-0002\]\s*Found\s+({_NUMBER})\s+net violations")
_ANT_PIN = re.compile(rf"ANT-0001\]\s*Found\s+({_NUMBER})\s+pin violations")


def parse_detailed_route_log(text: str) -> dict[str, float]:
    """Routed wirelength, per-layer breakdown and DRC violations from ``5_2_route.log``.

    The DRC count is taken from the *last* ``DRT-0199`` line: the detailed router
    iterates, and intermediate counts (e.g. 59 -> 29 -> 20 -> 0) are progress
    reports, not the final result.
    """
    out: dict[str, float] = {}

    totals = _DRT_TOTAL_WL.findall(text)
    if totals:
        value = to_float(totals[-1])
        if value is not None:
            out["detailed_route_wirelength_um"] = value

    layers: dict[str, float] = {}
    for layer, raw in _DRT_LAYER_WL.findall(text):
        value = to_float(raw)
        if value is not None:
            layers[layer] = value
    if layers:
        out["routed_layer_count"] = float(sum(1 for v in layers.values() if v > 0))

    violations = _DRT_VIOLATIONS.findall(text)
    if violations:
        value = to_float(violations[-1])
        if value is not None:
            out["drc_violations"] = int(value)

    for pattern, key in ((_ANT_NET, "antenna_net_violations"), (_ANT_PIN, "antenna_pin_violations")):
        found = pattern.findall(text)
        if found:
            value = to_float(found[-1])
            if value is not None:
                out[key] = int(value)

    return out


def parse_layer_wirelength(text: str) -> dict[str, float]:
    """Per-metal-layer routed wirelength, for the dashboard's layer breakdown."""
    layers: dict[str, float] = {}
    for layer, raw in _DRT_LAYER_WL.findall(text):
        value = to_float(raw)
        if value is not None:
            layers[layer] = value
    return layers


# ---------------------------------------------------------------------------
# Per-stage runtime / memory
# ---------------------------------------------------------------------------

# e.g. "Elapsed time: 0:32.15[h:]min:sec. CPU time: user 35.79 sys 14.18 (155%).
#       Peak memory: 976464KB."
_ELAPSED = re.compile(r"Elapsed time:\s*([0-9:.]+)\[h:\]min:sec")
_CPU_TIME = re.compile(rf"CPU time:\s*user\s+({_NUMBER})\s+sys\s+({_NUMBER})")
_PEAK_MEM = re.compile(rf"Peak memory:\s*({_NUMBER})\s*KB")


def parse_hms(value: str) -> float | None:
    """Convert ``0:32.15`` or ``1:02:03.5`` into seconds."""
    parts = value.strip().split(":")
    if not parts or len(parts) > 3:
        return None
    seconds = 0.0
    for part in parts:
        component = to_float(part)
        if component is None:
            return None
        seconds = seconds * 60.0 + component
    return seconds


@dataclass(frozen=True)
class StageRuntime:
    """Wall-clock, CPU and memory cost of one flow stage."""

    stage: str
    elapsed_s: float
    cpu_s: float | None = None
    peak_memory_mb: float | None = None


def parse_stage_trailer(stage: str, text: str) -> StageRuntime | None:
    """Extract the ``Elapsed time: ...`` trailer OpenROAD writes at the end of a log."""
    elapsed_matches = _ELAPSED.findall(text)
    if not elapsed_matches:
        return None
    elapsed = parse_hms(elapsed_matches[-1])
    if elapsed is None:
        return None

    cpu: float | None = None
    cpu_matches = _CPU_TIME.findall(text)
    if cpu_matches:
        user, sys_time = cpu_matches[-1]
        user_f, sys_f = to_float(user), to_float(sys_time)
        if user_f is not None and sys_f is not None:
            cpu = user_f + sys_f

    memory: float | None = None
    mem_matches = _PEAK_MEM.findall(text)
    if mem_matches:
        kb = to_float(mem_matches[-1])
        if kb is not None:
            memory = kb / 1024.0

    return StageRuntime(stage=stage, elapsed_s=elapsed, cpu_s=cpu, peak_memory_mb=memory)


#: Maps a stage-log prefix to the coarse flow phase it belongs to. Used to roll
#: per-stage runtimes up into the placement/routing/CTS totals the ranking
#: engine consumes.
STAGE_PHASES: dict[str, str] = {
    "1_": "synthesis",
    "2_": "floorplan",
    "3_": "placement",
    "4_": "cts",
    "5_": "routing",
    "6_": "finish",
}


def phase_for_stage(stage: str) -> str:
    """Classify a stage log name (e.g. ``3_3_place_gp``) into a flow phase."""
    for prefix, phase in STAGE_PHASES.items():
        if stage.startswith(prefix):
            return phase
    return "other"


def summarise_runtimes(runtimes: Iterable[StageRuntime]) -> dict[str, float]:
    """Roll per-stage runtimes up into per-phase and total figures."""
    per_phase: dict[str, float] = {}
    total = 0.0
    peak_memory = 0.0
    for runtime in runtimes:
        phase = phase_for_stage(runtime.stage)
        per_phase[phase] = per_phase.get(phase, 0.0) + runtime.elapsed_s
        total += runtime.elapsed_s
        if runtime.peak_memory_mb is not None:
            peak_memory = max(peak_memory, runtime.peak_memory_mb)

    out: dict[str, float] = {f"runtime_{k}_s": round(v, 3) for k, v in per_phase.items()}
    out["runtime_stages_total_s"] = round(total, 3)
    if peak_memory:
        out["peak_memory_mb"] = round(peak_memory, 1)
    return out
