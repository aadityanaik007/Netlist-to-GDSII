#!/usr/bin/env python3
"""Run the physical-design experiment sweep.

Examples
--------
    # run everything that has not run yet
    python scripts/run_experiments.py

    # see what would run, without launching anything
    python scripts/run_experiments.py --dry-run

    # retry only the experiments that failed or timed out
    python scripts/run_experiments.py --rerun-failed

    # run two specific configurations
    python scripts/run_experiments.py --only util50_dens0p7 util70_dens0p85
"""

from __future__ import annotations

import argparse
import sys

import _bootstrap  # noqa: F401  (side effect: sys.path)

from pdflow.config import ConfigError, FlowConfig, default_experiments_config_path, default_flow_config_path
from pdflow.experiments import ExperimentMatrix, render_config_mk
from pdflow.logging_setup import configure_logging
from pdflow.orfs import OrfsExecutionError, OrfsInvoker, format_command
from pdflow.runner import ExperimentRunner


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run OpenROAD physical-design experiments across a parameter matrix.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--flow-config", default=None, help="path to flow.yaml")
    parser.add_argument("--experiments", default=None, help="path to experiments.yaml")
    parser.add_argument("--only", nargs="+", metavar="ID", help="run only these experiment ids")
    parser.add_argument(
        "--rerun-failed",
        action="store_true",
        help="also rerun experiments previously recorded as failed or timed out",
    )
    parser.add_argument(
        "--force", action="store_true", help="rerun every selected experiment, even successful ones"
    )
    parser.add_argument(
        "--stop-on-failure",
        action="store_true",
        help="abort the sweep on the first failure (default: keep going)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the plan, the generated config, and the command, then exit",
    )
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

    try:
        selected = matrix.select(args.only)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.dry_run:
        to_run, to_skip = runner.plan(
            selected, rerun_failed=args.rerun_failed, force=args.force
        )
        print(f"Matrix: {len(matrix)} experiment(s); {len(selected)} selected")
        print(f"  would run:  {len(to_run)}")
        for experiment in to_run:
            print(f"    {experiment.exp_id:<24} {experiment.describe()}")
        print(f"  would skip: {len(to_skip)}")
        for experiment in to_skip:
            print(f"    {experiment.exp_id:<24} {experiment.describe()}")
        if to_run:
            sample = to_run[0]
            # Resolve derived parameters (without writing files) so the preview
            # matches exactly what a real run would use.
            derived = runner.resolve_derived_parameters(sample, write_files=False)
            print(f"\n--- generated config for {sample.exp_id} ---")
            print(
                render_config_mk(
                    sample, config.design, config.flow.common_variables, derived
                )
            )
            invoker = OrfsInvoker(config)
            command = invoker.build_command(
                config.paths.generated_configs / sample.config_filename(),
                sample.exp_id,
                container_name="pdflow-dry-run",
            )
            print(f"--- command for {sample.exp_id} ---")
            print(format_command(command))
        return 0

    try:
        records = runner.run_all(
            matrix,
            only=args.only,
            rerun_failed=args.rerun_failed,
            force=args.force,
            keep_going=not args.stop_on_failure,
        )
    except OrfsExecutionError as exc:
        print(f"cannot run the flow: {exc}", file=sys.stderr)
        return 3

    print()
    print(f"{'experiment':<24} {'status':<9} {'time(s)':>9}  parameters")
    print("-" * 78)
    for record in records:
        duration = f"{record.duration_s:.1f}" if record.duration_s is not None else "-"
        params = ", ".join(f"{k}={v}" for k, v in sorted(record.variables.items())) or "(defaults)"
        print(f"{record.experiment_id:<24} {record.status:<9} {duration:>9}  {params}")

    failed = [r for r in records if not r.succeeded]
    print()
    print(f"{len(records) - len(failed)}/{len(records)} succeeded")
    if failed:
        print("failed: " + ", ".join(r.experiment_id for r in failed))
        print("retry with:  python scripts/run_experiments.py --rerun-failed")
    print("\nNext:  python scripts/collect_metrics.py")
    # A failed configuration is a legitimate experimental result, not a tool
    # error, so the sweep still exits 0. Use the printed summary / status.json
    # to distinguish outcomes.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
