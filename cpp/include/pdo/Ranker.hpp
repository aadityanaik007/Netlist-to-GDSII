// Weighted-sum ranking of candidate physical-design configurations.
//
// score(candidate) = sum over metrics of  effectiveWeight(m) * normalized(m)
//
// with every term in 0..1 and the weights summing to 1, so the score itself
// lands in 0..1 and 1.0 would mean "best candidate on every single metric".

#ifndef PDO_RANKER_HPP
#define PDO_RANKER_HPP

#include <string>
#include <vector>

#include "pdo/Candidate.hpp"
#include "pdo/MetricSpec.hpp"
#include "pdo/Normalizer.hpp"

namespace pdo {

/// One metric's contribution to a candidate's score. Kept so the tool can show
/// *why* a candidate won, not just that it did.
struct ScoreTerm {
  std::string metricKey;
  std::string label;
  double raw = 0.0;
  double normalized = 0.0;
  double weight = 0.0;
  double contribution = 0.0;  ///< weight * normalized
  bool present = false;       ///< false when this candidate lacks the metric
};

/// A candidate with its score and rank.
struct RankedCandidate {
  Candidate candidate;
  double score = 0.0;
  int rank = 0;
  std::vector<ScoreTerm> terms;

  /// Sum of weights actually applied. Below 1.0 when the candidate was missing
  /// an optional metric, which is worth surfacing: its score is then computed on
  /// a smaller basis than its rivals'.
  double weightCovered = 0.0;
};

/// Scores and orders candidates according to a ScoringConfig.
class Ranker {
public:
  explicit Ranker(ScoringConfig config) : config_(std::move(config)) {}

  const ScoringConfig& config() const noexcept { return config_; }

  /// Score every candidate and return them sorted best-first with rank filled in.
  ///
  /// Optional metrics that a candidate did not report are skipped rather than
  /// treated as zero, and the weight it would have carried is renormalised
  /// across the metrics that *are* present. Otherwise a missing optional metric
  /// would look identical to scoring worst on it.
  std::vector<RankedCandidate> rank(const std::vector<Candidate>& candidates) const;

  /// The normaliser used for the most recent rank() call's candidate set.
  /// Rebuilt per call because ranges depend on which candidates are compared.
  Normalizer buildNormalizer(const std::vector<Candidate>& candidates) const {
    return Normalizer(candidates, config_);
  }

private:
  ScoringConfig config_;
};

}  // namespace pdo

#endif  // PDO_RANKER_HPP
