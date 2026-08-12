"""Bridge to the C++ ranking engine.

The UI does not re-implement scoring in Python -- it invokes the same
``pd_analyzer`` binary the command line uses and reads back its JSON. Keeping a
single implementation means the number shown in the UI is provably the number
the C++ engine computed.

The binary is a Linux ELF, so on a non-Linux host it runs inside the same
OpenROAD container the flow uses.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .config import FlowConfig

logger = logging.getLogger(__name__)

#: Location of the built binaries, relative to the repository root.
ANALYZER_RELATIVE = Path("cpp") / "build" / "pd_analyzer"


class AnalyzerError(RuntimeError):
    """Raised when the C++ analyzer cannot be run or fails."""


@dataclass
class ScoreTerm:
    metric: str
    present: bool
    raw: float
    normalized: float
    weight: float
    contribution: float


@dataclass
class RankedEntry:
    rank: int
    experiment_id: str
    score: float
    weight_covered: float = 0.0
    terms: list[ScoreTerm] = field(default_factory=list)

    def leading_metrics(self, threshold: float = 0.999) -> list[str]:
        """Metrics on which this candidate scored best among those compared.

        Terms whose weight is zero, or where every candidate tied (so the
        normaliser gave everyone 1.0), are excluded by the caller -- see
        :func:`describe_recommendation`.
        """
        return [t.metric for t in self.terms if t.present and t.normalized >= threshold]

    def term_value(self, metric: str) -> float | None:
        """Raw measured value of one metric, or None if this run lacks it."""
        for term in self.terms:
            if term.metric == metric:
                return term.raw if term.present else None
        return None


def analyzer_path(config: FlowConfig) -> Path:
    return config.repo_root / ANALYZER_RELATIVE


def analyzer_available(config: FlowConfig) -> bool:
    """True when the analyzer has been built."""
    path = analyzer_path(config)
    return path.is_file() or path.with_suffix(".exe").is_file()


def rank_experiments(
    config: FlowConfig,
    metrics_path: Path,
    ranking_path: Path,
    weights_path: Path | None = None,
    timeout_s: int = 120,
) -> list[RankedEntry]:
    """Run ``pd_analyzer`` over a metrics file and return the parsed ranking."""
    if not analyzer_available(config):
        raise AnalyzerError(
            "pd_analyzer has not been built. Run:  python scripts/build_cpp.py"
        )

    root = config.repo_root

    def relative(path: Path) -> str:
        try:
            return path.resolve().relative_to(root.resolve()).as_posix()
        except ValueError as exc:
            raise AnalyzerError(
                f"{path} is outside the repository, which the containerised "
                f"analyzer cannot reach"
            ) from exc

    ranking_path.parent.mkdir(parents=True, exist_ok=True)

    args = [
        "--metrics", relative(metrics_path),
        "--json", relative(ranking_path),
    ]
    if weights_path is not None and weights_path.is_file():
        args += ["--weights", relative(weights_path)]

    if config.execution.mode == "docker" and shutil.which("docker") is not None:
        argv = [
            "docker", "run", "--rm",
            "-v", f"{root}:/src",
            "-w", "/src",
            config.execution.docker.image,
            f"./{ANALYZER_RELATIVE.as_posix()}",
            *args,
        ]
    else:
        argv = [str(analyzer_path(config)), *args]

    logger.debug("running analyzer: %s", " ".join(argv))
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout_s, cwd=str(root)
        )
    except subprocess.TimeoutExpired as exc:
        raise AnalyzerError(f"pd_analyzer timed out after {timeout_s}s") from exc
    except OSError as exc:
        raise AnalyzerError(f"could not launch pd_analyzer: {exc}") from exc

    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise AnalyzerError(f"pd_analyzer failed (exit {result.returncode}): {detail}")

    return load_ranking(ranking_path)


def load_ranking(path: Path) -> list[RankedEntry]:
    """Parse the JSON written by ``pd_analyzer --json``."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AnalyzerError(f"could not read ranking from {path}: {exc}") from exc

    entries: list[RankedEntry] = []
    for item in payload.get("ranking", []):
        entries.append(
            RankedEntry(
                rank=int(item.get("rank", 0)),
                experiment_id=str(item.get("experiment_id", "")),
                score=float(item.get("score", 0.0)),
                weight_covered=float(item.get("weight_covered", 0.0)),
                terms=[
                    ScoreTerm(
                        metric=str(t.get("metric", "")),
                        present=bool(t.get("present", False)),
                        raw=float(t.get("raw", 0.0)),
                        normalized=float(t.get("normalized", 0.0)),
                        weight=float(t.get("weight", 0.0)),
                        contribution=float(t.get("contribution", 0.0)),
                    )
                    for t in item.get("terms", [])
                ],
            )
        )
    return entries


#: Human-readable names for the metrics that appear in a recommendation.
_FRIENDLY: dict[str, str] = {
    "wns_ns": "timing (WNS)",
    "tns_ns": "timing (TNS)",
    "setup_violations": "setup violations",
    "hold_violations": "hold violations",
    "congestion_total_usage_pct": "congestion",
    "congestion_overflow_total": "routing overflow",
    "detailed_route_wirelength_um": "wirelength",
    "runtime_total_s": "runtime",
    "power_total_w": "power",
    "design_area_um2": "area",
}


def describe_recommendation(entries: list[RankedEntry]) -> str:
    """One-sentence explanation of why the winner won.

    Only metrics that actually *differentiated* the candidates are named. A
    metric on which everything tied is normalised to 1.0 for every candidate, so
    claiming the winner "led" on it would be misleading -- with a single
    candidate, every metric ties and the sentence says so.
    """
    if not entries:
        return "No rankable configurations yet."

    best = entries[0]
    if len(entries) == 1:
        return (
            f"**{best.experiment_id}** is the only completed configuration, so there "
            f"is nothing to compare it against yet. Run another to get a recommendation."
        )

    # A metric is discriminating if candidates do not all share the same value.
    discriminating: set[str] = set()
    for term in best.terms:
        values = {
            round(e.term_value(term.metric), 9)
            for e in entries
            if e.term_value(term.metric) is not None
        }
        if len(values) > 1:
            discriminating.add(term.metric)

    leads = [
        _FRIENDLY.get(m, m)
        for m in best.leading_metrics()
        if m in discriminating
    ]

    runner_up = entries[1]
    margin = best.score - runner_up.score

    if leads:
        joined = ", ".join(leads[:-1]) + (" and " + leads[-1] if len(leads) > 1 else leads[0])
        if len(leads) == 1:
            joined = leads[0]
        return (
            f"**{best.experiment_id}** provides the best overall tradeoff "
            f"(score {best.score:.4f}, {margin:+.4f} vs {runner_up.experiment_id}). "
            f"It is the best of the {len(entries)} configurations on {joined}."
        )
    return (
        f"**{best.experiment_id}** provides the best overall tradeoff "
        f"(score {best.score:.4f}, {margin:+.4f} vs {runner_up.experiment_id}) "
        f"on the weighted combination of metrics, without leading outright on any "
        f"single one."
    )
