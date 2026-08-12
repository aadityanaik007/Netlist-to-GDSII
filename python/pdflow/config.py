"""Typed configuration objects loaded from ``configs/*.yaml``.

No path or tool setting is hardcoded anywhere else in the project; everything is
resolved from these dataclasses. All relative paths in the YAML are interpreted
relative to the repository root, which is discovered from this file's location.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import yaml

logger = logging.getLogger(__name__)

# python/pdflow/config.py -> python/pdflow -> python -> <repo root>
REPO_ROOT: Path = Path(__file__).resolve().parents[2]


class ConfigError(ValueError):
    """Raised when a configuration file is missing required data or malformed."""


def _require(mapping: Mapping[str, Any], key: str, context: str) -> Any:
    """Fetch ``key`` from ``mapping`` or raise a :class:`ConfigError` naming it."""
    if key not in mapping:
        raise ConfigError(f"missing required key '{key}' in {context}")
    return mapping[key]


@dataclass(frozen=True)
class DockerSettings:
    """How to invoke ORFS inside the official container image."""

    image: str
    orfs_root: str
    work_mount: str
    extra_args: tuple[str, ...] = ()

    @property
    def flow_dir(self) -> str:
        """The ORFS ``flow/`` directory inside the container; make's cwd."""
        return f"{self.orfs_root}/flow"

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DockerSettings:
        return cls(
            image=str(_require(data, "image", "execution.docker")),
            orfs_root=str(data.get("orfs_root", "/OpenROAD-flow-scripts")).rstrip("/"),
            work_mount=str(data.get("work_mount", "/work")).rstrip("/"),
            extra_args=tuple(str(a) for a in data.get("extra_args") or ()),
        )


@dataclass(frozen=True)
class NativeSettings:
    """How to invoke ORFS from a local clone (Linux hosts with OpenROAD installed)."""

    orfs_root: str

    @property
    def flow_dir(self) -> str:
        return f"{self.orfs_root.rstrip('/')}/flow"

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> NativeSettings:
        return cls(orfs_root=str(data.get("orfs_root", "/opt/OpenROAD-flow-scripts")))


@dataclass(frozen=True)
class ExecutionConfig:
    mode: str
    docker: DockerSettings
    native: NativeSettings

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ExecutionConfig:
        mode = str(data.get("mode", "docker")).lower()
        if mode not in {"docker", "native"}:
            raise ConfigError(
                f"execution.mode must be 'docker' or 'native', got {mode!r}"
            )
        return cls(
            mode=mode,
            docker=DockerSettings.from_dict(data.get("docker") or {"image": "openroad/orfs:latest"}),
            native=NativeSettings.from_dict(data.get("native") or {}),
        )


@dataclass(frozen=True)
class DesignConfig:
    """Which design/platform the flow targets."""

    platform: str
    name: str
    base_config: str

    @property
    def design_dir(self) -> str:
        """Directory of the stock design config, relative to the ORFS flow dir.

        ORFS normally infers ``DESIGN_DIR`` from ``dirname(DESIGN_CONFIG)``. Our
        generated configs live outside the ORFS tree, so generated files pin this
        explicitly.
        """
        return str(Path(self.base_config).parent).replace("\\", "/")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DesignConfig:
        return cls(
            platform=str(_require(data, "platform", "design")),
            name=str(_require(data, "name", "design")),
            base_config=str(_require(data, "base_config", "design")),
        )


@dataclass(frozen=True)
class PathsConfig:
    """Absolute, repo-root-anchored locations for everything we read or write."""

    work_home: Path
    analysis_dir: Path
    generated_configs: Path
    dashboard_dir: Path

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], root: Path) -> PathsConfig:
        def resolve(key: str, default: str) -> Path:
            raw = Path(str(data.get(key, default)))
            return raw if raw.is_absolute() else (root / raw)

        return cls(
            work_home=resolve("work_home", "results/orfs"),
            analysis_dir=resolve("analysis_dir", "results/analysis"),
            generated_configs=resolve("generated_configs", "configs/generated"),
            dashboard_dir=resolve("dashboard_dir", "results/dashboard"),
        )


@dataclass(frozen=True)
class FlowSettings:
    """ORFS variables and limits applied to every run."""

    common_variables: dict[str, str] = field(default_factory=dict)
    timeout_seconds: int = 3600
    target: str = "all"

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FlowSettings:
        raw_vars = data.get("common_variables") or {}
        if not isinstance(raw_vars, Mapping):
            raise ConfigError("flow.common_variables must be a mapping")
        return cls(
            # Make variables are strings; normalise now so downstream code never
            # has to care whether YAML parsed `0` as an int.
            common_variables={str(k): str(v) for k, v in raw_vars.items()},
            timeout_seconds=int(data.get("timeout_seconds", 3600)),
            target=str(data.get("target", "all")),
        )


@dataclass(frozen=True)
class FlowConfig:
    """Top-level configuration, mirroring ``configs/flow.yaml``."""

    execution: ExecutionConfig
    design: DesignConfig
    paths: PathsConfig
    flow: FlowSettings
    repo_root: Path

    @property
    def flow_dir(self) -> str:
        """ORFS ``flow/`` directory for the active execution mode."""
        if self.execution.mode == "docker":
            return self.execution.docker.flow_dir
        return self.execution.native.flow_dir

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], repo_root: Path | None = None) -> FlowConfig:
        root = repo_root or REPO_ROOT
        if not isinstance(data, Mapping):
            raise ConfigError("flow config root must be a mapping")
        return cls(
            execution=ExecutionConfig.from_dict(data.get("execution") or {}),
            design=DesignConfig.from_dict(_require(data, "design", "flow config")),
            paths=PathsConfig.from_dict(data.get("paths") or {}, root),
            flow=FlowSettings.from_dict(data.get("flow") or {}),
            repo_root=root,
        )

    @classmethod
    def load(cls, path: Path | str, repo_root: Path | None = None) -> FlowConfig:
        """Read and validate a flow config YAML file."""
        path = Path(path)
        if not path.is_file():
            raise ConfigError(f"flow config not found: {path}")
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ConfigError(f"invalid YAML in {path}: {exc}") from exc
        if data is None:
            raise ConfigError(f"flow config is empty: {path}")
        config = cls.from_dict(data, repo_root=repo_root)
        logger.debug("loaded flow config from %s (mode=%s)", path, config.execution.mode)
        return config


def default_flow_config_path(root: Path | None = None) -> Path:
    return (root or REPO_ROOT) / "configs" / "flow.yaml"


def default_experiments_config_path(root: Path | None = None) -> Path:
    return (root or REPO_ROOT) / "configs" / "experiments.yaml"
