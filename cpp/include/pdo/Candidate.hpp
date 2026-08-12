// A candidate physical-design configuration and its measured metrics.

#ifndef PDO_CANDIDATE_HPP
#define PDO_CANDIDATE_HPP

#include <map>
#include <optional>
#include <string>
#include <vector>

namespace pdo {

class ScoringConfig;

/// One experiment: the parameters that defined it plus everything measured.
///
/// Metrics are stored in a std::map keyed by metric name rather than as fixed
/// fields. Runs legitimately produce different metric sets (a run that died in
/// placement has no routing numbers), and the Python collector can add new
/// metrics without a C++ change. Ordered map over unordered_map: the sets are
/// tiny, and deterministic iteration order keeps output stable.
class Candidate {
public:
  Candidate() = default;
  Candidate(std::string id, std::string status)
      : id_(std::move(id)), status_(std::move(status)) {}

  const std::string& id() const noexcept { return id_; }
  const std::string& status() const noexcept { return status_; }
  void setStatus(std::string status) { status_ = std::move(status); }

  const std::map<std::string, std::string>& parameters() const noexcept {
    return parameters_;
  }
  const std::map<std::string, double>& metrics() const noexcept { return metrics_; }

  void setParameter(const std::string& key, std::string value) {
    parameters_[key] = std::move(value);
  }
  void setMetric(const std::string& key, double value) { metrics_[key] = value; }

  bool hasMetric(const std::string& key) const { return metrics_.count(key) > 0; }

  /// nullopt when the metric was never measured -- deliberately distinct from 0.
  std::optional<double> metric(const std::string& key) const;

  /// Compact "CORE_UTILIZATION=60, PLACE_DENSITY=0.7" description.
  std::string describeParameters() const;

  /// True when the run completed and produced a layout.
  bool succeeded() const { return status_ == "success"; }

private:
  std::string id_;
  std::string status_ = "unknown";
  std::map<std::string, std::string> parameters_;
  std::map<std::string, double> metrics_;
};

/// Why a candidate could not be ranked.
struct ValidationIssue {
  std::string candidateId;
  std::string reason;
  std::vector<std::string> missingMetrics;
};

/// Result of splitting candidates into rankable and not-rankable.
struct ValidationReport {
  std::vector<Candidate> usable;
  std::vector<ValidationIssue> rejected;

  bool empty() const noexcept { return usable.empty(); }
};

/// Partition candidates by whether they carry every required metric.
///
/// Candidates whose run failed, or that are missing a required metric, are
/// rejected rather than scored with substituted values. Substituting a default
/// would let a broken run outrank a good one.
ValidationReport validateCandidates(const std::vector<Candidate>& candidates,
                                    const ScoringConfig& config);

/// Load candidates from the JSON written by `scripts/collect_metrics.py`.
std::vector<Candidate> loadCandidatesFromJsonFile(const std::string& path);

/// Load candidates from the flat CSV written by `scripts/collect_metrics.py`.
/// Columns prefixed `param_` become parameters; all other numeric columns
/// become metrics.
std::vector<Candidate> loadCandidatesFromCsvFile(const std::string& path);

/// Dispatch on file extension (.json / .csv).
std::vector<Candidate> loadCandidates(const std::string& path);

}  // namespace pdo

#endif  // PDO_CANDIDATE_HPP
