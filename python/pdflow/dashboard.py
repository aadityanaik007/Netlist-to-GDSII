"""A lightweight static results dashboard: a few PNG plots plus one HTML page.

Deliberately not a web application. It reads the JSON written by
`collect_metrics.py` (and, if present, the ranking written by `pd_analyzer`),
renders plots with matplotlib, and emits a single self-contained HTML file.

Charting conventions applied here:

* One measure per axis -- never a second y-scale. Two measures of different
  units become two panels, not one overloaded chart.
* Light and dark variants of every plot; the page picks one via
  ``prefers-color-scheme``. A PNG cannot restyle itself, so both are rendered.
* Colours come from a palette validated for colour-vision deficiency. Three
  light-mode hues fall below 3:1 contrast on the light surface, so every chart
  that uses them carries direct value labels, and the page always includes the
  full data table -- identity is never carried by colour alone.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import matplotlib

matplotlib.use("Agg")  # no display needed; render straight to PNG
import matplotlib.pyplot as plt  # noqa: E402

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Theme:
    """Chart colours for one appearance mode."""

    name: str
    surface: str
    ink: str
    secondary: str
    muted: str
    grid: str
    axis: str
    series: tuple[str, ...]


LIGHT = Theme(
    name="light",
    surface="#fcfcfb",
    ink="#0b0b0b",
    secondary="#52514e",
    muted="#898781",
    grid="#e1e0d9",
    axis="#c3c2b7",
    series=("#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300"),
)

DARK = Theme(
    name="dark",
    surface="#1a1a19",
    ink="#ffffff",
    secondary="#c3c2b7",
    muted="#898781",
    grid="#2c2c2a",
    axis="#383835",
    series=("#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300"),
)

#: Flow phases shown in the runtime breakdown, in execution order.
RUNTIME_PHASES: tuple[tuple[str, str], ...] = (
    ("runtime_synthesis_s", "synthesis"),
    ("runtime_floorplan_s", "floorplan"),
    ("runtime_placement_s", "placement"),
    ("runtime_cts_s", "CTS"),
    ("runtime_routing_s", "routing"),
    ("runtime_finish_s", "finish"),
)

#: Columns of the HTML table: (metric key, header, decimals).
TABLE_COLUMNS: tuple[tuple[str, str, int], ...] = (
    ("wns_ns", "WNS (ns)", 4),
    ("tns_ns", "TNS (ns)", 4),
    ("setup_violations", "setup viol", 0),
    ("hold_violations", "hold viol", 0),
    ("detailed_route_wirelength_um", "wirelength (um)", 0),
    ("congestion_total_usage_pct", "congestion (%)", 2),
    ("congestion_overflow_total", "overflow", 0),
    ("achieved_utilization_pct", "utilization (%)", 1),
    ("place_density_effective", "density (eff)", 3),
    ("design_area_um2", "area (um^2)", 0),
    ("power_total_w", "power (W)", 6),
    ("drc_violations", "DRC", 0),
    ("runtime_total_s", "runtime (s)", 1),
)


def _style(theme: Theme, axes: plt.Axes) -> None:
    """Apply recessive chrome: hairline grid, no top/right spines, muted ticks."""
    axes.set_facecolor(theme.surface)
    axes.grid(True, color=theme.grid, linewidth=0.8, alpha=0.9)
    axes.set_axisbelow(True)
    for side in ("top", "right"):
        axes.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        axes.spines[side].set_color(theme.axis)
        axes.spines[side].set_linewidth(1.0)
    axes.tick_params(colors=theme.muted, labelsize=9, length=0)
    for label in (*axes.get_xticklabels(), *axes.get_yticklabels()):
        label.set_color(theme.secondary)


def _new_figure(theme: Theme, width: float, height: float, ncols: int = 1):
    figure, axes = plt.subplots(1, ncols, figsize=(width, height), dpi=140)
    figure.patch.set_facecolor(theme.surface)
    axes_list = list(axes) if ncols > 1 else [axes]
    for axis in axes_list:
        _style(theme, axis)
    return figure, axes_list


def _save(figure, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, bbox_inches="tight", facecolor=figure.get_facecolor())
    plt.close(figure)
    logger.debug("wrote %s", path)
    return path


def _get(record: Mapping[str, Any], key: str) -> float | None:
    value = record.get("metrics", {}).get(key)
    return float(value) if isinstance(value, (int, float)) else None


# ---------------------------------------------------------------------------
# Plots
# ---------------------------------------------------------------------------


def plot_tradeoff(records: Sequence[Mapping[str, Any]], theme: Theme, path: Path) -> Path:
    """Achieved utilization against congestion, wirelength and runtime.

    Three panels rather than one chart with three y-axes: the measures have
    different units, and overlaying them on a shared scale would imply a
    relationship between their magnitudes that does not exist.
    """
    panels = (
        ("congestion_total_usage_pct", "Congestion (% of tracks used)", 0),
        ("detailed_route_wirelength_um", "Routed wirelength (um)", 1),
        ("runtime_total_s", "Total runtime (s)", 2),
    )
    figure, axes = _new_figure(theme, 13.5, 4.0, ncols=3)

    for axis, (key, title, slot) in zip(axes, panels):
        points = [
            (_get(r, "achieved_utilization_pct"), _get(r, key), r["experiment_id"])
            for r in records
        ]
        points = [(x, y, name) for x, y, name in points if x is not None and y is not None]
        points.sort(key=lambda item: item[0])
        if not points:
            continue

        colour = theme.series[slot]
        # Scatter, NOT a line. Several configurations land on the same achieved
        # utilization (utilization is not the only swept parameter), so joining
        # them would draw vertical jumps and imply a single-valued relationship
        # that does not exist.
        axis.scatter([p[0] for p in points], [p[1] for p in points],
                     s=70, color=colour, edgecolor=theme.surface, linewidth=1.8,
                     zorder=3)

        # Selective labels only: the extremes. Labelling every point produced
        # unreadable overlapping text, and a number on every mark is noise.
        lowest = min(points, key=lambda p: p[1])
        highest = max(points, key=lambda p: p[1])
        for x, y, _ in {id(lowest): lowest, id(highest): highest}.values():
            text = f"{y:,.0f}" if abs(y) >= 100 else f"{y:.2f}"
            axis.annotate(text, (x, y), textcoords="offset points", xytext=(0, 11),
                          ha="center", fontsize=9, color=theme.ink, fontweight="bold")

        axis.set_title(title, color=theme.ink, fontsize=11, pad=12, loc="left")
        axis.set_xlabel("Achieved core utilization (%)", color=theme.secondary, fontsize=9)
        axis.margins(x=0.16, y=0.26)

    figure.suptitle(
        "Physical-design tradeoff: denser chips route harder",
        color=theme.ink, fontsize=13, x=0.005, ha="left", y=1.06,
    )
    return _save(figure, path)


def plot_ranking(ranking: Sequence[Mapping[str, Any]], theme: Theme, path: Path) -> Path:
    """Overall weighted score per configuration, best at the top.

    One colour for every bar: colour encodes the entity, never its rank, so the
    winner is marked with a label instead of a different hue.
    """
    entries = sorted(ranking, key=lambda e: float(e.get("score", 0.0)))
    names = [e["experiment_id"] for e in entries]
    scores = [float(e.get("score", 0.0)) for e in entries]

    height = max(2.6, 0.52 * len(entries) + 1.4)
    figure, (axis,) = _new_figure(theme, 9.0, height)
    axis.grid(axis="y", visible=False)

    positions = range(len(entries))
    axis.barh(list(positions), scores, height=0.62, color=theme.series[0], zorder=3)
    axis.set_yticks(list(positions))
    axis.set_yticklabels(names)
    axis.set_xlabel("Weighted score (1.0 = best on every metric)",
                    color=theme.secondary, fontsize=9)
    axis.set_xlim(0, max(scores + [0.0]) * 1.22 or 1.0)

    best_index = len(entries) - 1
    for index, score in enumerate(scores):
        suffix = "   <- best" if index == best_index else ""
        axis.annotate(f"{score:.4f}{suffix}", (score, index),
                      textcoords="offset points", xytext=(8, 0), va="center",
                      fontsize=9, color=theme.ink if index == best_index else theme.secondary,
                      fontweight="bold" if index == best_index else "normal")

    axis.set_title("Configuration ranking", color=theme.ink, fontsize=13, pad=14, loc="left")
    return _save(figure, path)


def plot_runtime_stages(
    records: Sequence[Mapping[str, Any]], theme: Theme, path: Path
) -> Path:
    """Where the runtime goes, per configuration.

    A stacked bar because the parts sum to a meaningful whole (the flow's total
    stage time). Segments are separated by a surface-coloured gap so adjacent
    fills never touch.
    """
    usable = [
        r for r in records
        if any(_get(r, key) is not None for key, _ in RUNTIME_PHASES)
    ]
    if not usable:
        raise ValueError("no runtime data to plot")

    names = [r["experiment_id"] for r in usable]
    height = max(2.8, 0.52 * len(usable) + 1.6)
    figure, (axis,) = _new_figure(theme, 10.5, height)
    axis.grid(axis="y", visible=False)

    positions = list(range(len(usable)))
    left = [0.0] * len(usable)
    for slot, (key, label) in enumerate(RUNTIME_PHASES):
        values = [_get(r, key) or 0.0 for r in usable]
        axis.barh(positions, values, left=left, height=0.62,
                  color=theme.series[slot % len(theme.series)], label=label,
                  edgecolor=theme.surface, linewidth=2.0, zorder=3)
        for index, value in enumerate(values):
            # Label only segments wide enough to hold text.
            if value >= 4.0:
                axis.annotate(f"{value:.0f}", (left[index] + value / 2.0, index),
                              ha="center", va="center", fontsize=8,
                              color="#ffffff", fontweight="bold")
            left[index] += value

    axis.set_yticks(positions)
    axis.set_yticklabels(names)
    axis.set_xlabel("Stage runtime (s, summed from OpenROAD per-stage logs)",
                    color=theme.secondary, fontsize=9)
    axis.set_title("Runtime breakdown by flow stage", color=theme.ink, fontsize=13,
                   pad=14, loc="left")

    legend = axis.legend(loc="upper center", bbox_to_anchor=(0.5, -0.16), ncol=6,
                         frameon=False, fontsize=9)
    for text in legend.get_texts():
        text.set_color(theme.secondary)
    return _save(figure, path)


# ---------------------------------------------------------------------------
# HTML page
# ---------------------------------------------------------------------------


def _format(value: float | None, decimals: int) -> str:
    if value is None:
        return "&mdash;"
    if decimals == 0:
        return f"{value:,.0f}"
    return f"{value:.{decimals}f}"


def _table_html(
    records: Sequence[Mapping[str, Any]], rank_by_id: Mapping[str, int]
) -> str:
    header = "".join(f"<th>{escape(title)}</th>" for _, title, _ in TABLE_COLUMNS)
    ordered = sorted(records, key=lambda r: rank_by_id.get(r["experiment_id"], 10**6))

    rows: list[str] = []
    for record in ordered:
        experiment_id = record["experiment_id"]
        rank = rank_by_id.get(experiment_id)
        params = ", ".join(f"{k}={v}" for k, v in sorted(record.get("variables", {}).items()))
        cells = "".join(
            f"<td class='num'>{_format(_get(record, key), decimals)}</td>"
            for key, _, decimals in TABLE_COLUMNS
        )
        status = escape(str(record.get("status", "?")))
        rows.append(
            "<tr>"
            f"<td class='num'>{rank if rank is not None else '&mdash;'}</td>"
            f"<td><strong>{escape(experiment_id)}</strong>"
            f"<div class='params'>{escape(params) or '(stock defaults)'}</div></td>"
            f"<td>{status}</td>{cells}</tr>"
        )

    return (
        "<table><thead><tr><th>rank</th><th>configuration</th><th>status</th>"
        f"{header}</tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PD Optimizer &mdash; {design} results</title>
<style>
  :root {{
    --surface: #fcfcfb; --plane: #f9f9f7; --ink: #0b0b0b; --secondary: #52514e;
    --muted: #898781; --grid: #e1e0d9; --border: rgba(11,11,11,0.10);
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      --surface: #1a1a19; --plane: #0d0d0d; --ink: #ffffff; --secondary: #c3c2b7;
      --muted: #898781; --grid: #2c2c2a; --border: rgba(255,255,255,0.10);
    }}
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 2rem 1.25rem 4rem;
    background: var(--plane); color: var(--ink);
    font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
    line-height: 1.55;
  }}
  main {{ max-width: 1200px; margin: 0 auto; }}
  h1 {{ font-size: 1.5rem; margin: 0 0 .25rem; }}
  h2 {{ font-size: 1.1rem; margin: 2.5rem 0 .75rem; }}
  .sub {{ color: var(--secondary); font-size: .9rem; margin: 0 0 1.5rem; }}
  .card {{
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 10px; padding: 1rem; margin-bottom: 1rem; overflow-x: auto;
  }}
  .card img {{ display: block; max-width: 100%; height: auto; }}
  .tiles {{ display: flex; flex-wrap: wrap; gap: .75rem; margin-bottom: 1.5rem; }}
  .tile {{
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 10px; padding: .75rem 1rem; min-width: 150px;
  }}
  .tile .k {{ font-size: .72rem; text-transform: uppercase; letter-spacing: .04em;
              color: var(--muted); }}
  .tile .v {{ font-size: 1.4rem; font-weight: 600; }}
  table {{ border-collapse: collapse; width: 100%; font-size: .84rem; }}
  th, td {{ padding: .45rem .6rem; text-align: left;
            border-bottom: 1px solid var(--grid); white-space: nowrap; }}
  th {{ color: var(--muted); font-weight: 600; font-size: .74rem;
        text-transform: uppercase; letter-spacing: .03em; }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .params {{ color: var(--muted); font-size: .72rem; font-weight: 400;
             white-space: normal; }}
  .note {{ color: var(--secondary); font-size: .85rem;
           border-left: 3px solid var(--grid); padding-left: .9rem; margin: 1rem 0; }}
  code {{ background: var(--plane); border: 1px solid var(--border);
          border-radius: 4px; padding: .1rem .3rem; font-size: .82rem; }}
  pre {{ background: var(--surface); border: 1px solid var(--border);
         border-radius: 8px; padding: .9rem; overflow-x: auto; font-size: .8rem; }}
</style>
</head>
<body>
<main>
  <h1>Netlist-to-GDSII Physical Design Optimizer</h1>
  <p class="sub">{design} on {platform} &mdash; {count} configurations, all metrics
     parsed from reports generated by OpenROAD and OpenSTA.</p>

  <div class="tiles">{tiles}</div>

  <h2>Tradeoff</h2>
  <div class="card">{tradeoff}</div>

  <h2>Ranking</h2>
  <div class="card">{ranking}</div>
  {ranking_note}

  <h2>Runtime</h2>
  <div class="card">{runtime}</div>

  <h2>All measured metrics</h2>
  <div class="card">{table}</div>

  <h2>Opening the layout in the OpenROAD GUI</h2>
  <p class="note">The plots above summarise the numbers. To see the actual chip,
     open the final OpenROAD database for any configuration:</p>
  <pre>{gui}</pre>
</main>
</body>
</html>
"""


def _picture(stem: str) -> str:
    """A <picture> that swaps the dark PNG in under prefers-color-scheme."""
    return (
        "<picture>"
        f'<source srcset="{stem}_dark.png" media="(prefers-color-scheme: dark)">'
        f'<img src="{stem}_light.png" alt="{stem.replace("_", " ")} chart">'
        "</picture>"
    )


def _tiles(records: Sequence[Mapping[str, Any]], best: str | None) -> str:
    completed = sum(1 for r in records if r.get("status") == "success")
    def _best_metric(key: str, decimals: int) -> str:
        values = [_get(r, key) for r in records]
        values = [v for v in values if v is not None]
        return _format(min(values), decimals) if values else "&mdash;"

    entries = [
        ("configurations", str(len(records))),
        ("reached GDSII", f"{completed}/{len(records)}"),
        ("best configuration", escape(best) if best else "&mdash;"),
        ("best wirelength (um)", _best_metric("detailed_route_wirelength_um", 0)),
        ("best congestion (%)", _best_metric("congestion_total_usage_pct", 2)),
    ]
    return "".join(
        f"<div class='tile'><div class='k'>{k}</div><div class='v'>{v}</div></div>"
        for k, v in entries
    )


def build_dashboard(
    metrics_path: Path,
    output_dir: Path,
    ranking_path: Path | None = None,
    design: str = "gcd",
    platform: str = "nangate45",
    gui_command: str = "",
) -> Path:
    """Render every plot (light + dark) and write ``index.html``. Returns its path."""
    payload = json.loads(metrics_path.read_text(encoding="utf-8"))
    records: list[Mapping[str, Any]] = payload.get("experiments", [])
    if not records:
        raise ValueError(f"no experiments in {metrics_path}")

    ranking: list[Mapping[str, Any]] = []
    if ranking_path is not None and ranking_path.is_file():
        ranking = json.loads(ranking_path.read_text(encoding="utf-8")).get("ranking", [])

    output_dir.mkdir(parents=True, exist_ok=True)

    for theme in (LIGHT, DARK):
        plot_tradeoff(records, theme, output_dir / f"tradeoff_{theme.name}.png")
        plot_runtime_stages(records, theme, output_dir / f"runtime_stages_{theme.name}.png")
        if ranking:
            plot_ranking(ranking, theme, output_dir / f"ranking_{theme.name}.png")

    rank_by_id = {e["experiment_id"]: int(e["rank"]) for e in ranking}
    best = ranking[0]["experiment_id"] if ranking else None

    ranking_html = (
        _picture("ranking")
        if ranking
        else "<p class='note'>No ranking available. Build the C++ analyzer and run it "
             "with <code>--json results/analysis/ranking.json</code>, then rebuild "
             "this dashboard.</p>"
    )
    ranking_note = (
        "<p class='note'>Scores are <em>relative to the configurations compared</em>. "
        "A metric on which every configuration is identical cannot discriminate and "
        "is scored 1.0 for all of them.</p>"
        if ranking
        else ""
    )

    html = _PAGE.format(
        design=escape(design),
        platform=escape(platform),
        count=len(records),
        tiles=_tiles(records, best),
        tradeoff=_picture("tradeoff"),
        ranking=ranking_html,
        ranking_note=ranking_note,
        runtime=_picture("runtime_stages"),
        table=_table_html(records, rank_by_id),
        gui=escape(gui_command),
    )

    index = output_dir / "index.html"
    index.write_text(html, encoding="utf-8")
    logger.info("wrote %s", index)
    return index
