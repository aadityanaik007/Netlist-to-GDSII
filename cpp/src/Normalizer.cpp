#include "pdo/Normalizer.hpp"

#include <algorithm>
#include <optional>

#include "pdo/Candidate.hpp"

namespace pdo {

Normalizer::Normalizer(const std::vector<Candidate>& candidates,
                       const ScoringConfig& config) {
  const auto observe = [this, &candidates](const MetricSpec& metric) {
    MetricRange range;
    bool first = true;
    for (const Candidate& candidate : candidates) {
      const std::optional<double> value = candidate.metric(metric.key);
      if (!value.has_value()) {
        continue;
      }
      if (first) {
        range.min = *value;
        range.max = *value;
        first = false;
      } else {
        range.min = std::min(range.min, *value);
        range.max = std::max(range.max, *value);
      }
      ++range.count;
    }
    if (range.count > 0) {
      ranges_[metric.key] = range;
    }
  };

  for (const MetricSpec& metric : config.metrics()) {
    observe(metric);
  }
  // Informational metrics are ranged too, so the table can show relative
  // position for them even though they never affect the score.
  for (const MetricSpec& metric : config.informational()) {
    observe(metric);
  }
}

double Normalizer::normalize(const MetricSpec& metric, double raw) const {
  const auto it = ranges_.find(metric.key);
  if (it == ranges_.end() || it->second.degenerate()) {
    return 1.0;
  }
  const MetricRange& range = it->second;
  const double fraction = (raw - range.min) / range.span();
  const double score =
      metric.direction == Direction::HigherIsBetter ? fraction : 1.0 - fraction;
  // Clamp guards against a raw value from outside the observed set (e.g. when a
  // caller normalises a candidate that was not part of the range computation).
  return std::clamp(score, 0.0, 1.0);
}

const MetricRange* Normalizer::range(const std::string& key) const {
  const auto it = ranges_.find(key);
  return it == ranges_.end() ? nullptr : &it->second;
}

}  // namespace pdo
