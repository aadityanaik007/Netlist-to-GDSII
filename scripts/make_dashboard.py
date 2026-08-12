#!/usr/bin/env python3
"""Render the results dashboard: comparison plots plus a static HTML page.

Examples
--------
    python scripts/make_dashboard.py
    python scripts/make_dashboard.py --open
"""

from __future__ import annotations

import argparse
import sys
import webbrowser

import _bootstrap  # noqa: F401  (side effect: sys.path)

from pdflow.config import ConfigError, FlowConfig, default_flow_config_path
from pdflow.dashboard import build_dashboard
from pdflow.logging_setup import configure_logging
from pdflow.paths import variant_paths


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build the static results dashboard.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--flow-config", default=None, help="path to flow.yaml")
    parser.add_argument("--metrics", default=None, help="override metrics.json path")
    parser.add_argument("--ranking", default=None, help="override ranking.json path")
    parser.add_argument("--out", default=None, help="override output directory")
    parser.add_argument("--open", action="store_true", help="open the page in a browser")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(verbose=args.verbose)

    try:
        config = FlowConfig.load(args.flow_config or default_flow_config_path())
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    metrics_path = args.metrics or (config.paths.analysis_dir / "metrics.json")
    ranking_path = args.ranking or (config.paths.analysis_dir / "ranking.json")
    output_dir = args.out or config.paths.dashboard_dir

    from pathlib import Path

    metrics_path = Path(metrics_path)
    ranking_path = Path(ranking_path)
    output_dir = Path(output_dir)

    if not metrics_path.is_file():
        print(
            f"error: {metrics_path} not found.\n"
            "       Run:  python scripts/collect_metrics.py",
            file=sys.stderr,
        )
        return 1

    # The GUI command shown on the page points at the top-ranked configuration
    # when one is known, so the reader can open exactly the layout that won.
    variant = "base"
    if ranking_path.is_file():
        import json

        ranking = json.loads(ranking_path.read_text(encoding="utf-8")).get("ranking", [])
        if ranking:
            variant = ranking[0]["experiment_id"]
    odb = variant_paths(config, variant).final_odb
    image = config.execution.docker.image
    gui_command = (
        f"# open the layout for '{variant}' in the OpenROAD GUI\n"
        f"docker run --rm -it \\\n"
        f"  -e DISPLAY=$DISPLAY -v /tmp/.X11-unix:/tmp/.X11-unix \\\n"
        f"  -v \"{config.paths.work_home}:/work\" {image} \\\n"
        f"  openroad -gui /work/results/{config.design.platform}/{config.design.name}/"
        f"{variant}/6_final.odb\n\n"
        f"# host file: {odb}\n"
        f"# On Windows/macOS an X server is required (VcXsrv, X410 or XQuartz).\n"
        f"# On Linux, run: xhost +local:docker   before the command above."
    )

    try:
        index = build_dashboard(
            metrics_path=metrics_path,
            output_dir=output_dir,
            ranking_path=ranking_path,
            design=config.design.name,
            platform=config.design.platform,
            gui_command=gui_command,
        )
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"\ndashboard: {index}")
    for plot in sorted(output_dir.glob("*.png")):
        print(f"  plot:    {plot.name}")
    if args.open:
        webbrowser.open(index.resolve().as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
