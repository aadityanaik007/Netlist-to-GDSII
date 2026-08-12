#!/usr/bin/env python3
"""Parse every completed experiment's reports into structured CSV + JSON.

Reads the run records written by `run_experiments.py`, parses the reports
OpenROAD and OpenSTA actually generated, and writes:

    results/analysis/metrics.json   full nested record (input to pd_analyzer)
    results/analysis/metrics.csv    flat table (spreadsheet friendly)

No value is hardcoded; everything comes out of a generated report.

Examples
--------
    python scripts/collect_metrics.py
    python scripts/collect_metrics.py --include-failed
"""

from __future__ import annotations

import argparse
import sys

import _bootstrap  # noqa: F401  (side effect: sys.path)

from pdflow.config import ConfigError, FlowConfig, default_experiments_config_path, default_flow_config_path
from pdflow.experiments import ExperimentMatrix
from pdflow.logging_setup import configure_logging
from pdflow.metrics import collect_from_config, summarise, write_csv, write_json
from pdflow.runner import ExperimentRunner


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Collect QoR metrics from completed OpenROAD experiments.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--flow-config", default=None, help="path to flow.yaml")
    parser.add_argument("--experiments", default=None, help="path to experiments.yaml")
    parser.add_argument(
        "--include-failed",
        action="store_true",
        help="also emit records for failed runs (partial metrics, excluded from ranking)",
    )
    parser.add_argument("--csv", default=None, help="override CSV output path")
    parser.add_argument("--json", default=None, help="override JSON output path")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(verbose=args.verbose)

    try:
        config = FlowConfig.load(args.flow_config or default_flow_config_path())
        matrix = ExperimentMatrix.load(args.experiments or default_experiments_config_path())
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    runner = ExperimentRunner(config)
    records = []
    skipped: list[str] = []

    for experiment in matrix:
        run = runner.load_record(experiment.exp_id)
        if run is None:
            skipped.append(f"{experiment.exp_id} (never run)")
            continue
        if not run.succeeded and not args.include_failed:
            skipped.append(f"{experiment.exp_id} (status={run.status})")
            continue
        records.append(
            collect_from_config(
                config,
                experiment_id=experiment.exp_id,
                variables=experiment.variables,
                status=run.status,
                wall_clock_s=run.duration_s,
            )
        )

    if not records:
        print(
            "No experiment results found. Run the flow first:\n"
            "    python scripts/run_experiments.py",
            file=sys.stderr,
        )
        return 1

    json_path = args.json or (config.paths.analysis_dir / "metrics.json")
    csv_path = args.csv or (config.paths.analysis_dir / "metrics.csv")
    write_json(records, json_path)
    write_csv(records, csv_path)

    print()
    print(summarise(records))
    print()

    incomplete = [r for r in records if not r.complete]
    if incomplete:
        print("Incomplete records (will be excluded from ranking):")
        for record in incomplete:
            print(f"  {record.experiment_id}: missing {', '.join(record.missing_metrics)}")
        print()
    if skipped:
        print("Not collected: " + "; ".join(skipped))
        print()

    metric_count = len({k for r in records for k in r.metrics})
    print(f"{len(records)} experiment(s), {metric_count} distinct metrics")
    print(f"  {json_path}")
    print(f"  {csv_path}")
    print("\nNext:  cpp/build/pd_analyzer --metrics results/analysis/metrics.json --explain")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
