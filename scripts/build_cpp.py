#!/usr/bin/env python3
"""Configure, build and test the C++ analysis engines.

On Linux hosts with cmake and a C++17 compiler this builds natively. Everywhere
else (including Windows) it builds inside the same OpenROAD container the flow
uses, so no local C++ toolchain is required.

Examples
--------
    python scripts/build_cpp.py            # configure + build + run tests
    python scripts/build_cpp.py --no-tests
    python scripts/build_cpp.py --clean --sanitize
    python scripts/build_cpp.py --native   # force a host build
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

import _bootstrap  # noqa: F401  (side effect: sys.path)

from pdflow.config import ConfigError, FlowConfig, default_flow_config_path
from pdflow.logging_setup import configure_logging

CPP_DIR_NAME = "cpp"
BUILD_DIR_NAME = "build"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build the C++ analyzers (in Docker unless --native).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--flow-config", default=None, help="path to flow.yaml")
    parser.add_argument("--native", action="store_true", help="build on the host, not in Docker")
    parser.add_argument("--clean", action="store_true", help="delete the build directory first")
    parser.add_argument("--no-tests", action="store_true", help="skip running ctest")
    parser.add_argument(
        "--sanitize", action="store_true", help="build with address+UB sanitizers"
    )
    parser.add_argument(
        "--build-type", default="Release", help="CMAKE_BUILD_TYPE (default Release)"
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    return parser


def shell_script(build_type: str, sanitize: bool, run_tests: bool, cpp_dir: str) -> str:
    """The command sequence, identical for native and container builds."""
    steps = [
        "set -e",
        f"cd {cpp_dir}",
        (
            f"cmake -S . -B {BUILD_DIR_NAME} "
            f"-DCMAKE_BUILD_TYPE={build_type} "
            f"-DPDO_SANITIZE={'ON' if sanitize else 'OFF'}"
        ),
        f"cmake --build {BUILD_DIR_NAME} --parallel",
    ]
    if run_tests:
        steps.append(f"ctest --test-dir {BUILD_DIR_NAME} --output-on-failure")
    return " && ".join(steps)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(verbose=args.verbose)

    try:
        config = FlowConfig.load(args.flow_config or default_flow_config_path())
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    repo_root = config.repo_root
    cpp_dir = repo_root / CPP_DIR_NAME
    if not (cpp_dir / "CMakeLists.txt").is_file():
        print(f"error: no CMakeLists.txt under {cpp_dir}", file=sys.stderr)
        return 1

    if args.clean:
        build_dir = cpp_dir / BUILD_DIR_NAME
        if build_dir.is_dir():
            shutil.rmtree(build_dir, ignore_errors=True)
            print(f"removed {build_dir}")

    run_tests = not args.no_tests
    use_native = args.native or (
        config.execution.mode == "native" and shutil.which("cmake") is not None
    )

    if use_native:
        if shutil.which("cmake") is None:
            print(
                "error: --native requested but cmake is not on PATH.\n"
                "       Drop --native to build inside the OpenROAD container.",
                file=sys.stderr,
            )
            return 1
        script = shell_script(args.build_type, args.sanitize, run_tests, str(cpp_dir))
        argv_cmd = ["bash", "-c", script]
    else:
        if shutil.which("docker") is None:
            print(
                "error: docker not found and no native toolchain selected.\n"
                "       Install Docker Desktop, or run with --native on a host that\n"
                "       has cmake and a C++17 compiler.",
                file=sys.stderr,
            )
            return 1
        image = config.execution.docker.image
        # The repo is mounted at /src; the build tree lands in cpp/build on the
        # host so the documented `cpp/build/pd_analyzer` path works afterwards.
        script = shell_script(args.build_type, args.sanitize, run_tests, f"/src/{CPP_DIR_NAME}")
        argv_cmd = [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{repo_root}:/src",
            image,
            "bash",
            "-c",
            script,
        ]
        print(f"building inside {image}")

    print(f"$ {' '.join(argv_cmd[:3])} ...\n")
    result = subprocess.run(argv_cmd)
    if result.returncode != 0:
        print(f"\nbuild failed (exit {result.returncode})", file=sys.stderr)
        return result.returncode

    binaries = [
        cpp_dir / BUILD_DIR_NAME / name for name in ("pd_analyzer", "netlist_analyzer")
    ]
    print("\nbuilt:")
    for binary in binaries:
        exists = binary.is_file() or binary.with_suffix(".exe").is_file()
        print(f"  {'ok ' if exists else '?? '} {binary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
