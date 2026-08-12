"""Experiment matrix definition, expansion, and ORFS config generation.

An *experiment* is one point in the physical-design parameter space: a set of
ORFS Make variables plus a stable identifier used for its `FLOW_VARIANT` and its
results directory.

The design is deliberately parameter-agnostic. Adding a new knob (e.g.
``CORE_ASPECT_RATIO`` or ``CTS_CLUSTER_SIZE``) means adding one line to
``configs/experiments.yaml`` -- no code change.
"""

from __future__ import annotations

import itertools
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

import yaml

from .config import ConfigError, DesignConfig

logger = logging.getLogger(__name__)

#: Fallback short names used when the config supplies no abbreviation.
_DEFAULT_ABBREVIATIONS: dict[str, str] = {
    "CORE_UTILIZATION": "util",
    "PLACE_DENSITY": "dens",
    "CLOCK_PERIOD_NS": "clk",
    "CORE_ASPECT_RATIO": "ar",
    "CORE_MARGIN": "margin",
    "TNS_END_PERCENT": "tns",
    "CTS_CLUSTER_SIZE": "cts",
    "PLACE_DENSITY_LB_ADDON": "densadd",
}

#: Parameters that are NOT ORFS Make variables. They identify an experiment and
#: appear in its id, but the runner translates them into generated files plus the
#: ORFS variables that point at those files.
#:
#: ``CLOCK_PERIOD_NS`` lives inside the design's SDC (Tcl), not the Makefile, so
#: it becomes a generated .sdc file plus ``SDC_FILE``. Emitting it as a Make
#: variable would be silently ignored by ORFS.
DERIVED_PARAMETERS: frozenset[str] = frozenset({"CLOCK_PERIOD_NS"})

_SLUG_UNSAFE = re.compile(r"[^0-9a-zA-Z]+")


def format_value(value: Any) -> str:
    """Render a YAML scalar as a Make variable value.

    Floats are emitted without scientific notation or trailing zeros so that
    ``0.60`` and ``0.6`` produce the same, stable experiment id.
    """
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float):
        text = f"{value:.10f}".rstrip("0").rstrip(".")
        return text or "0"
    return str(value)


def slugify(value: Any) -> str:
    """Turn a parameter value into a filesystem- and Make-safe token."""
    text = format_value(value)
    # '.' is legal in a directory name but hurts readability of ids like
    # `util60_dens0.60`; 'p' for "point" is the common EDA convention.
    text = text.replace(".", "p").replace("-", "neg")
    return _SLUG_UNSAFE.sub("", text)


@dataclass(frozen=True)
class Experiment:
    """One physical-design configuration to run."""

    exp_id: str
    variables: dict[str, str]
    #: Where this point came from: "sweep" or "extra". Purely informational.
    origin: str = "sweep"

    def config_filename(self) -> str:
        return f"{self.exp_id}.mk"

    def describe(self) -> str:
        if not self.variables:
            return "(stock design defaults)"
        return ", ".join(f"{k}={v}" for k, v in sorted(self.variables.items()))

    def orfs_variables(self) -> dict[str, str]:
        """Variables that go straight into the generated config.mk.

        Derived parameters are excluded; the runner turns those into generated
        files and their corresponding ORFS variables instead.
        """
        return {k: v for k, v in self.variables.items() if k not in DERIVED_PARAMETERS}

    def clock_period_ns(self) -> float | None:
        """Requested target clock period, or None when this experiment sweeps none."""
        raw = self.variables.get("CLOCK_PERIOD_NS")
        if raw is None or raw == "":
            return None
        try:
            return float(raw)
        except ValueError:
            return None


def make_experiment_id(
    variables: Mapping[str, Any],
    abbreviations: Mapping[str, str] | None = None,
) -> str:
    """Build a stable, readable id such as ``util60_dens0p6``.

    Keys are sorted so the id does not depend on YAML ordering.
    """
    if not variables:
        return "default"
    abbrev = {**_DEFAULT_ABBREVIATIONS, **(abbreviations or {})}
    parts: list[str] = []
    for key in sorted(variables):
        short = abbrev.get(key, _SLUG_UNSAFE.sub("", key.lower()))
        parts.append(f"{short}{slugify(variables[key])}")
    return "_".join(parts)


def _expand_axes(
    axes: Mapping[str, Sequence[Any]],
    method: str,
) -> Iterator[dict[str, Any]]:
    """Yield one dict per point in the parameter space."""
    if not axes:
        return
    names = sorted(axes)
    value_lists = [list(axes[name]) for name in names]

    if method == "product":
        for combo in itertools.product(*value_lists):
            yield dict(zip(names, combo))
    elif method == "zip":
        lengths = {len(v) for v in value_lists}
        if len(lengths) > 1:
            raise ConfigError(
                f"sweep.method 'zip' requires equal-length axes, got "
                f"{ {n: len(v) for n, v in zip(names, value_lists)} }"
            )
        for combo in zip(*value_lists):
            yield dict(zip(names, combo))
    else:
        raise ConfigError(f"sweep.method must be 'product' or 'zip', got {method!r}")


@dataclass(frozen=True)
class ExperimentMatrix:
    """The full set of experiments described by ``configs/experiments.yaml``."""

    experiments: tuple[Experiment, ...]
    abbreviations: dict[str, str] = field(default_factory=dict)

    def __iter__(self) -> Iterator[Experiment]:
        return iter(self.experiments)

    def __len__(self) -> int:
        return len(self.experiments)

    def get(self, exp_id: str) -> Experiment | None:
        return next((e for e in self.experiments if e.exp_id == exp_id), None)

    def select(self, only: Iterable[str] | None) -> tuple[Experiment, ...]:
        """Filter to the given ids, raising if any id is unknown."""
        if not only:
            return self.experiments
        wanted = list(only)
        known = {e.exp_id for e in self.experiments}
        unknown = [i for i in wanted if i not in known]
        if unknown:
            raise ConfigError(
                f"unknown experiment id(s): {', '.join(unknown)}. "
                f"Available: {', '.join(sorted(known))}"
            )
        return tuple(e for e in self.experiments if e.exp_id in set(wanted))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ExperimentMatrix:
        if not isinstance(data, Mapping):
            raise ConfigError("experiments config root must be a mapping")

        abbreviations = {
            str(k): str(v) for k, v in (data.get("abbreviations") or {}).items()
        }
        defaults = {
            str(k): format_value(v) for k, v in (data.get("defaults") or {}).items()
        }

        experiments: list[Experiment] = []
        seen: dict[str, str] = {}

        def add(exp: Experiment) -> None:
            if exp.exp_id in seen:
                raise ConfigError(
                    f"duplicate experiment id {exp.exp_id!r} "
                    f"(from {seen[exp.exp_id]} and {exp.origin})"
                )
            seen[exp.exp_id] = exp.origin
            experiments.append(exp)

        sweep = data.get("sweep") or {}
        if sweep:
            # Constants apply to every sweep point but NOT to `extra` entries, so
            # a reference run such as `stock_defaults` stays genuinely stock.
            # They also never appear in the experiment id, since they do not vary.
            raw_constants = sweep.get("constants") or {}
            if not isinstance(raw_constants, Mapping):
                raise ConfigError("sweep.constants must be a mapping")
            constants = {str(k): format_value(v) for k, v in raw_constants.items()}

            axes = sweep.get("axes") or {}
            if not isinstance(axes, Mapping):
                raise ConfigError("sweep.axes must be a mapping of name -> list")
            for name, values in axes.items():
                if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
                    raise ConfigError(f"sweep.axes.{name} must be a list of values")
                if not values:
                    raise ConfigError(f"sweep.axes.{name} must not be empty")
            method = str(sweep.get("method", "product")).lower()
            for point in _expand_axes(axes, method):
                add(
                    Experiment(
                        exp_id=make_experiment_id(point, abbreviations),
                        variables={
                            **defaults,
                            **constants,
                            **{k: format_value(v) for k, v in point.items()},
                        },
                        origin="sweep",
                    )
                )

        for entry in data.get("extra") or []:
            if not isinstance(entry, Mapping):
                raise ConfigError("each item in `extra` must be a mapping")
            raw_vars = entry.get("variables") or {}
            if not isinstance(raw_vars, Mapping):
                raise ConfigError("extra[].variables must be a mapping")
            point = {str(k): format_value(v) for k, v in raw_vars.items()}
            exp_id = str(entry.get("name") or make_experiment_id(point, abbreviations))
            add(Experiment(exp_id=exp_id, variables={**defaults, **point}, origin="extra"))

        if not experiments:
            raise ConfigError(
                "experiment matrix is empty; define `sweep.axes` and/or `extra`"
            )
        logger.debug("expanded matrix to %d experiment(s)", len(experiments))
        return cls(experiments=tuple(experiments), abbreviations=abbreviations)

    @classmethod
    def load(cls, path: Path | str) -> ExperimentMatrix:
        path = Path(path)
        if not path.is_file():
            raise ConfigError(f"experiments config not found: {path}")
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ConfigError(f"invalid YAML in {path}: {exc}") from exc
        if data is None:
            raise ConfigError(f"experiments config is empty: {path}")
        return cls.from_dict(data)


def render_config_mk(
    experiment: Experiment,
    design: DesignConfig,
    common_variables: Mapping[str, str] | None = None,
    extra_variables: Mapping[str, str] | None = None,
) -> str:
    """Render the ORFS ``config.mk`` fragment for one experiment.

    Two non-obvious constraints are encoded here (both learned the hard way, see
    docs/BUILD_JOURNAL.md Step 5):

    1. ``$(FLOW_HOME)`` is unusable -- the ORFS Makefile includes DESIGN_CONFIG
       before it defines FLOW_HOME. Paths must be relative to the ORFS ``flow/``
       directory, which is make's working directory.
    2. Overrides must come *after* the include, because the stock design config
       assigns some variables unconditionally with ``=``.
    """
    # Derived parameters (e.g. CLOCK_PERIOD_NS) are dropped here; the runner
    # supplies the ORFS variables they translate into via `extra_variables`.
    merged: dict[str, str] = {
        **(common_variables or {}),
        **experiment.orfs_variables(),
        **(extra_variables or {}),
    }

    lines: list[str] = [
        "# ---------------------------------------------------------------------",
        f"# GENERATED FILE -- do not edit by hand. Experiment: {experiment.exp_id}",
        "# Produced by pdflow.experiments.render_config_mk",
        "# ---------------------------------------------------------------------",
        "#",
        "# Paths below are relative to the ORFS flow/ directory (make's cwd):",
        "# $(FLOW_HOME) is NOT yet defined when this file is included.",
        "",
        "# ORFS infers DESIGN_DIR from dirname(DESIGN_CONFIG) with `?=`. This file",
        "# lives outside the ORFS tree, so pin it to the real design directory.",
        f"export DESIGN_DIR = {design.design_dir}",
        "",
        "# Inherit every known-good setting from the stock design...",
        f"include {design.base_config}",
        "",
        "# ...then override, AFTER the include so `=` assignments above lose.",
    ]
    if merged:
        width = max(len(k) for k in merged)
        for key in sorted(merged):
            lines.append(f"export {key.ljust(width)} = {merged[key]}")
    else:
        lines.append("# (no overrides -- stock design defaults)")
    lines.append("")
    return "\n".join(lines)


def write_config_mk(
    experiment: Experiment,
    design: DesignConfig,
    output_dir: Path,
    common_variables: Mapping[str, str] | None = None,
    extra_variables: Mapping[str, str] | None = None,
) -> Path:
    """Write the experiment's generated config and return its path."""
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / experiment.config_filename()
    path.write_text(
        render_config_mk(experiment, design, common_variables, extra_variables),
        encoding="utf-8",
    )
    logger.debug("wrote generated config %s", path)
    return path
