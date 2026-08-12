"""Generating per-experiment SDC timing constraints.

Core utilization and placement density are plain ORFS Make variables, so
sweeping them only needs a generated ``config.mk``. **Target clock period is
different**: it lives inside the design's SDC file, which is Tcl.

An SDC (Synopsys Design Constraints) file tells the tools how fast the chip is
supposed to run. The one line that matters here is::

    set clk_period 0.46

Everything else in the file -- input/output delays, clock latency -- is derived
from it, so substituting that single value rescales the whole constraint set
consistently.

Why this matters beyond convenience: ORFS derives ``clock_period.txt`` from
``SDC_FILE`` and feeds it to ABC during synthesis (``Makefile:257`` and
``scripts/synth_preamble.tcl:219``). Overriding the SDC therefore re-targets
*synthesis as well as* place-and-route, so a clock-period sweep is a genuine
end-to-end experiment rather than a post-synthesis re-annotation.
"""

from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path

from .config import FlowConfig

logger = logging.getLogger(__name__)

#: Matches `set clk_period 0.46`, tolerating extra whitespace.
_CLK_PERIOD = re.compile(r"^(\s*set\s+clk_period\s+)([0-9.eE+-]+)(\s*(?:;.*)?)$", re.MULTILINE)


class SdcError(RuntimeError):
    """Raised when the base SDC cannot be read or does not expose a clock period."""


def substitute_clock_period(sdc_text: str, period_ns: float) -> str:
    """Return ``sdc_text`` with its clock period replaced by ``period_ns``.

    Raises SdcError if the file has no ``set clk_period`` line. Failing loudly is
    deliberate: silently returning the text unchanged would produce a sweep whose
    axis does nothing, which is exactly the class of bug documented in
    BUILD_JOURNAL Step 7.
    """
    if period_ns <= 0:
        raise SdcError(f"clock period must be positive, got {period_ns}")

    replacement, count = _CLK_PERIOD.subn(
        lambda m: f"{m.group(1)}{period_ns:g}{m.group(3)}", sdc_text
    )
    if count == 0:
        raise SdcError(
            "base SDC has no 'set clk_period <value>' line, so the clock period "
            "cannot be overridden for this design. Sweep CLOCK_PERIOD_NS only for "
            "designs whose SDC follows the ORFS convention."
        )
    if count > 1:
        logger.warning("base SDC sets clk_period %d times; all were replaced", count)
    return replacement


def _container_path_to_flow_relative(config: FlowConfig, sdc_path: str) -> str:
    """Resolve the design's SDC path relative to the ORFS flow directory."""
    # ORFS designs set SDC_FILE = $(DESIGN_HOME)/$(PLATFORM)/$(DESIGN_NAME)/constraint.sdc
    # and DESIGN_HOME defaults to ./designs.
    return sdc_path or f"designs/{config.design.platform}/{config.design.name}/constraint.sdc"


def fetch_base_sdc(config: FlowConfig, cache_dir: Path) -> str:
    """Read the design's stock SDC, caching it next to the generated files.

    In docker mode the file lives inside the image, so it is read out with a
    one-off ``docker run`` and cached; subsequent calls hit the cache.
    """
    cache = cache_dir / f"_base_{config.design.platform}_{config.design.name}.sdc"
    if cache.is_file():
        return cache.read_text(encoding="utf-8")

    relative = _container_path_to_flow_relative(config, "")
    cache.parent.mkdir(parents=True, exist_ok=True)

    if config.execution.mode == "docker":
        docker = config.execution.docker
        path = f"{docker.flow_dir}/{relative}"
        result = subprocess.run(
            ["docker", "run", "--rm", docker.image, "cat", path],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise SdcError(
                f"could not read the design SDC at {path} from image "
                f"{docker.image}: {result.stderr.strip()}"
            )
        text = result.stdout
    else:
        path = Path(config.execution.native.flow_dir) / relative
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise SdcError(f"could not read the design SDC at {path}: {exc}") from exc

    if not text.strip():
        raise SdcError("the design SDC is empty")

    cache.write_text(text, encoding="utf-8")
    logger.debug("cached base SDC at %s", cache)
    return text


def write_experiment_sdc(
    config: FlowConfig,
    experiment_id: str,
    period_ns: float,
    output_dir: Path,
) -> Path:
    """Write a clock-period-adjusted SDC for one experiment and return its path."""
    base = fetch_base_sdc(config, output_dir)
    adjusted = substitute_clock_period(base, period_ns)

    header = (
        "# ---------------------------------------------------------------------\n"
        f"# GENERATED FILE -- do not edit by hand. Experiment: {experiment_id}\n"
        f"# Target clock period overridden to {period_ns:g} ns.\n"
        "# Produced by pdflow.sdc.write_experiment_sdc\n"
        "# ---------------------------------------------------------------------\n"
    )
    path = output_dir / f"{experiment_id}.sdc"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(header + adjusted, encoding="utf-8")
    logger.debug("wrote %s (clock period %g ns)", path, period_ns)
    return path


def read_clock_period(sdc_text: str) -> float | None:
    """Extract the clock period from SDC text, or None if absent."""
    match = _CLK_PERIOD.search(sdc_text)
    if match is None:
        return None
    try:
        return float(match.group(2))
    except ValueError:
        return None
