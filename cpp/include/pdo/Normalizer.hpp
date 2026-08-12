// Min-max normalisation of raw metrics onto a common 0..1 "goodness" scale.
//
// Metrics arrive in wildly different units: nanoseconds, microns, watts,
// percentages, seconds, counts. They cannot be summed directly -- a wirelength
// of 3600 um would swamp a WNS of 0.02 ns no matter what weights were applied.
// Normalisation removes the units so the weights genuinely control the outcome.
//
// After normalisation, 1.0 always means "best among the candidates compared" and
// 0.0 means "worst", regardless of whether the underlying metric is
// lower-is-better or higher-is-better.

#ifndef PDO_NORMALIZER_HPP
#define PDO_NORMALIZER_HPP

#include <map>
#include <string>
#include <vector>

#include "pdo/MetricSpec.hpp"

namespace pdo {

class Candidate;

/// Observed spread of one metric across the candidate set.
struct MetricRange {
  double min = 0.0;
  double max = 0.0;
  std::size_t count = 0;

  /// True when every candidate reported the same value (or only one did).
  bool degenerate() const noexcept { return !(max > min); }
  double span() const noexcept { return max - min; }
};

/// Normalises raw metric values against the observed range of a candidate set.
///
/// Normalisation is *relative*: scores describe how candidates compare to each
/// other, not absolute quality. Adding or removing a candidate can change every
/// score, which is the correct behaviour for "pick the best of these N".
class Normalizer {
public:
  Normalizer(const std::vector<Candidate>& candidates, const ScoringConfig& config);

  /// Map a raw value onto 0..1 where 1 is best.
  ///
  /// Degenerate ranges (all candidates equal) return 1.0. Such a metric cannot
  /// discriminate between candidates, so awarding everyone full marks leaves the
  /// ranking to the metrics that actually differ. Because the same constant is
  /// added to every candidate, this choice cannot change the final order.
  double normalize(const MetricSpec& metric, double raw) const;

  /// Observed range for a metric, or nullptr if no candidate reported it.
  const MetricRange* range(const std::string& key) const;

  const std::map<std::string, MetricRange>& ranges() const noexcept { return ranges_; }

private:
  std::map<std::string, MetricRange> ranges_;
};

}  // namespace pdo

#endif  // PDO_NORMALIZER_HPP
