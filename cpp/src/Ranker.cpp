#include "pdo/Ranker.hpp"

#include <algorithm>
#include <optional>

namespace pdo {

std::vector<RankedCandidate> Ranker::rank(const std::vector<Candidate>& candidates) const {
  std::vector<RankedCandidate> ranked;
  if (candidates.empty()) {
    return ranked;
  }

  const Normalizer normalizer(candidates, config_);
  ranked.reserve(candidates.size());

  for (const Candidate& candidate : candidates) {
    RankedCandidate entry;
    entry.candidate = candidate;

    double weightedSum = 0.0;
    double weightCovered = 0.0;

    for (const MetricSpec& metric : config_.metrics()) {
      const double weight = config_.effectiveWeight(metric);
      if (weight <= 0.0) {
        continue;
      }

      ScoreTerm term;
      term.metricKey = metric.key;
      term.label = metric.label;
      term.weight = weight;

      const std::optional<double> raw = candidate.metric(metric.key);
      if (raw.has_value()) {
        term.present = true;
        term.raw = *raw;
        term.normalized = normalizer.normalize(metric, *raw);
        term.contribution = weight * term.normalized;
        weightedSum += term.contribution;
        weightCovered += weight;
      }
      entry.terms.push_back(std::move(term));
    }

    // Renormalise over the weight actually applied so that a candidate missing
    // an optional metric is judged on the metrics it does have, rather than
    // being implicitly scored zero on the absent one.
    entry.weightCovered = weightCovered;
    entry.score = weightCovered > 0.0 ? weightedSum / weightCovered : 0.0;
    ranked.push_back(std::move(entry));
  }

  std::stable_sort(ranked.begin(), ranked.end(),
                   [](const RankedCandidate& a, const RankedCandidate& b) {
                     if (a.score != b.score) {
                       return a.score > b.score;  // higher score first
                     }
                     // Deterministic tie-break so output is reproducible.
                     return a.candidate.id() < b.candidate.id();
                   });

  // Equal scores share a rank (competition ranking: 1, 2, 2, 4).
  for (std::size_t i = 0; i < ranked.size(); ++i) {
    if (i > 0 && ranked[i].score == ranked[i - 1].score) {
      ranked[i].rank = ranked[i - 1].rank;
    } else {
      ranked[i].rank = static_cast<int>(i) + 1;
    }
  }
  return ranked;
}

}  // namespace pdo
