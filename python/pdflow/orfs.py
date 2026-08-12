"""Thin execution layer over OpenROAD Flow Scripts.

This module knows *how to launch ORFS* and nothing about experiments, metrics,
or ranking. It supports two backends:

``docker``
    Runs the official ``openroad/orfs`` image, bind-mounting the repo's work
    home and generated-config directory into the container.
``native``
    Runs ``make`` directly against a local ORFS clone (Linux hosts that already
    have OpenROAD installed).

Everything OpenROAD does -- synthesis, floorplanning, placement, CTS, routing,
extraction, STA -- is OpenROAD's own work. This file only builds a command line
and supervises the process.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from .config import FlowConfig

logger = logging.getLogger(__name__)


class OrfsExecutionError(RuntimeError):
    """Raised when the flow could not be launched at all (as opposed to failing)."""


@dataclass(frozen=True)
class InvocationResult:
    """Outcome of a single ORFS invocation."""

    command: tuple[str, ...]
    returncode: int
    duration_s: float
    timed_out: bool
    stdout_path: Path
    stderr_path: Path

    @property
    def succeeded(self) -> bool:
        return self.returncode == 0 and not self.timed_out

    def tail(self, path: Path, lines: int = 15) -> str:
        """Last ``lines`` of a captured stream, for error messages."""
        try:
            content = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return "<unavailable>"
        return "\n".join(content[-lines:])


class OrfsInvoker:
    """Builds and runs ORFS commands for a given :class:`FlowConfig`."""

    def __init__(self, config: FlowConfig) -> None:
        self._config = config

    # -- command construction -------------------------------------------------

    def _make_args(
        self,
        design_config: str,
        flow_variant: str,
        work_home: str,
        target: str,
        extra_variables: Mapping[str, str] | None = None,
    ) -> list[str]:
        """The `make` portion of the command, shared by both backends.

        Variables are passed on the make command line (rather than as environment
        variables) because command-line assignments have the highest precedence in
        GNU Make -- they beat even unconditional `=` inside included makefiles.
        """
        args = [
            "make",
            f"WORK_HOME={work_home}",
            f"FLOW_VARIANT={flow_variant}",
            f"DESIGN_CONFIG={design_config}",
        ]
        for key in sorted(extra_variables or {}):
            args.append(f"{key}={extra_variables[key]}")
        args.append(target)
        return args

    def build_command(
        self,
        design_config_path: Path,
        flow_variant: str,
        target: str | None = None,
        extra_variables: Mapping[str, str] | None = None,
        container_name: str | None = None,
    ) -> list[str]:
        """Assemble the full argv for one ORFS run."""
        cfg = self._config
        target = target or cfg.flow.target

        if cfg.execution.mode == "docker":
            docker = cfg.execution.docker
            # The generated config directory is mounted read-only; translate the
            # host path of this experiment's config into its container path.
            container_config = f"/configs/{design_config_path.name}"
            make_args = self._make_args(
                design_config=container_config,
                flow_variant=flow_variant,
                work_home=docker.work_mount,
                target=target,
                extra_variables=extra_variables,
            )
            inner = f"cd {docker.flow_dir} && exec " + " ".join(make_args)
            argv = [
                "docker",
                "run",
                "--rm",
                "--name",
                container_name or f"pdflow-{uuid.uuid4().hex[:12]}",
                "-v",
                f"{cfg.paths.work_home}:{docker.work_mount}",
                "-v",
                f"{cfg.paths.generated_configs}:/configs:ro",
                *docker.extra_args,
                docker.image,
                "bash",
                "-c",
                inner,
            ]
            return argv

        # native
        make_args = self._make_args(
            design_config=str(design_config_path),
            flow_variant=flow_variant,
            work_home=str(cfg.paths.work_home),
            target=target,
            extra_variables=extra_variables,
        )
        return make_args

    # -- execution ------------------------------------------------------------

    def preflight(self) -> None:
        """Fail fast with a clear message if the backend is unusable."""
        cfg = self._config
        if cfg.execution.mode == "docker":
            if shutil.which("docker") is None:
                raise OrfsExecutionError(
                    "docker executable not found on PATH. Install Docker Desktop, "
                    "or set execution.mode: native in configs/flow.yaml."
                )
            probe = subprocess.run(
                ["docker", "image", "inspect", cfg.execution.docker.image],
                capture_output=True,
                text=True,
            )
            if probe.returncode != 0:
                raise OrfsExecutionError(
                    f"docker image {cfg.execution.docker.image!r} is not available "
                    f"locally. Run:  docker pull {cfg.execution.docker.image}"
                )
        else:
            flow_dir = Path(cfg.execution.native.flow_dir)
            if not (flow_dir / "Makefile").is_file():
                raise OrfsExecutionError(
                    f"no ORFS Makefile at {flow_dir}. Set execution.native.orfs_root "
                    f"in configs/flow.yaml to a valid OpenROAD-flow-scripts clone."
                )

    def run(
        self,
        design_config_path: Path,
        flow_variant: str,
        stdout_path: Path,
        stderr_path: Path,
        target: str | None = None,
        extra_variables: Mapping[str, str] | None = None,
        timeout_s: int | None = None,
    ) -> InvocationResult:
        """Execute one ORFS run, streaming stdout/stderr to files.

        Output is written to files rather than held in memory: a full ORFS log for
        a large design is tens of megabytes, and we want it preserved on disk for
        the metrics parsers regardless of success or failure.
        """
        cfg = self._config
        timeout_s = timeout_s if timeout_s is not None else cfg.flow.timeout_seconds
        container_name = f"pdflow-{flow_variant}-{uuid.uuid4().hex[:8]}"

        argv = self.build_command(
            design_config_path=design_config_path,
            flow_variant=flow_variant,
            target=target,
            extra_variables=extra_variables,
            container_name=container_name,
        )

        stdout_path.parent.mkdir(parents=True, exist_ok=True)
        stderr_path.parent.mkdir(parents=True, exist_ok=True)

        # Working directory only matters for the native backend; docker ignores it.
        cwd = (
            cfg.execution.native.flow_dir
            if cfg.execution.mode == "native"
            else None
        )

        logger.debug("exec: %s", " ".join(argv))
        started = time.monotonic()
        timed_out = False

        with stdout_path.open("w", encoding="utf-8") as out, stderr_path.open(
            "w", encoding="utf-8"
        ) as err:
            proc = subprocess.Popen(argv, stdout=out, stderr=err, cwd=cwd)
            try:
                returncode = proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                logger.error(
                    "experiment %s exceeded %ss; terminating", flow_variant, timeout_s
                )
                self._terminate(proc, container_name)
                returncode = -1

        duration = time.monotonic() - started
        return InvocationResult(
            command=tuple(argv),
            returncode=returncode,
            duration_s=duration,
            timed_out=timed_out,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
        )

    def _terminate(self, proc: subprocess.Popen, container_name: str) -> None:
        """Stop a runaway run.

        For docker, killing the *client* process leaves the container running, so
        the container is killed by name first.
        """
        if self._config.execution.mode == "docker":
            subprocess.run(
                ["docker", "kill", container_name],
                capture_output=True,
                text=True,
                check=False,
            )
        proc.kill()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:  # pragma: no cover - defensive
            logger.warning("process for %s did not exit after kill", container_name)


def format_command(argv: Sequence[str]) -> str:
    """Render an argv for logs/journals, quoting anything containing spaces."""
    return " ".join(f'"{a}"' if " " in a else a for a in argv)
