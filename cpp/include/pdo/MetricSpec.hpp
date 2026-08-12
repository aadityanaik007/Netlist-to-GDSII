// What we measure, which direction is "good", and how much each metric counts.
//
// Every metric carries an explicit Direction and a written rationale. That is
// not decoration: whether a number is good when large or small is the single
// most error-prone part of a scoring system, and getting it backwards silently
// produces a confident, wrong answer.

#ifndef PDO_METRIC_SPEC_HPP
#define PDO_METRIC_SPEC_HPP

#include <cstddef>
#include <stdexcept>
#include <string>
#include <vector>

namespace pdo {

class JsonValue;

/// Which way is better for a metric.
enum class Direction {
  /// Smaller values score higher (wirelength, runtime, violations, power).
  LowerIsBetter,
  /// Larger values score higher (WNS and TNS, which are <= 0 when violated, so
  /// "closer to zero" == "larger" == "better").
  HigherIsBetter,
};

std::string toString(Direction direction);
Direction directionFromString(const std::string& text);

class ConfigError : public std::runtime_error {
public:
  explicit ConfigError(const std::string& message) : std::runtime_error(message) {}
};

/// A weighted category of metrics (timing, congestion, wirelength, runtime, ppa).
struct MetricGroup {
  std::string name;
  double weight = 0.0;
  std::string description;
};

/// One scored metric.
struct MetricSpec {
  std::string key;        ///< column/field name produced by the Python collector
  std::string label;      ///< short header used in the comparison table
  std::string group;      ///< which MetricGroup it belongs to
  Direction direction = Direction::LowerIsBetter;
  double share = 1.0;     ///< relative weight inside its group
  bool required = true;   ///< a candidate missing this metric cannot be ranked
  std::string rationale;  ///< why this direction is correct, printed by --explain
};

/// The complete scoring model: groups, metrics, and the weights tying them together.
///
/// Weights are normalised rather than required to sum to 1, so a user can write
/// "timing: 45, congestion: 20" or "timing: 0.45, congestion: 0.20" and get the
/// same result.
class ScoringConfig {
public:
  /// The built-in model, used when no --weights file is supplied.
  static ScoringConfig defaults();
  static ScoringConfig fromJson(const JsonValue& root);
  static ScoringConfig fromFile(const std::string& path);

  const std::vector<MetricGroup>& groups() const noexcept { return groups_; }
  const std::vector<MetricSpec>& metrics() const noexcept { return metrics_; }

  /// Metrics that every candidate must supply to be ranked.
  std::vector<std::string> requiredMetricKeys() const;

  /// Final weight of a metric in the overall score: the metric's normalised
  /// share of its group, times the group's normalised weight. Summing this over
  /// all metrics yields 1.0.
  double effectiveWeight(const MetricSpec& metric) const;

  /// Metrics reported in the table but never scored (power, area, DRC count...).
  const std::vector<MetricSpec>& informational() const noexcept { return informational_; }

  /// Throws ConfigError if groups are missing, weights are negative, or a metric
  /// references an unknown group.
  void validate() const;

private:
  double groupWeight(const std::string& name) const;
  double groupShareTotal(const std::string& name) const;
  double totalGroupWeight() const;

  std::vector<MetricGroup> groups_;
  std::vector<MetricSpec> metrics_;
  std::vector<MetricSpec> informational_;
};

}  // namespace pdo

#endif  // PDO_METRIC_SPEC_HPP
