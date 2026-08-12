#include "pdo/Candidate.hpp"

#include <algorithm>
#include <sstream>
#include <stdexcept>

#include "pdo/Csv.hpp"
#include "pdo/Json.hpp"
#include "pdo/MetricSpec.hpp"

namespace pdo {
namespace {

std::string toLower(std::string text) {
  std::transform(text.begin(), text.end(), text.begin(),
                 [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
  return text;
}

bool endsWith(const std::string& text, const std::string& suffix) {
  return text.size() >= suffix.size() &&
         text.compare(text.size() - suffix.size(), suffix.size(), suffix) == 0;
}

constexpr const char* kParamPrefix = "param_";

}  // namespace

std::optional<double> Candidate::metric(const std::string& key) const {
  const auto it = metrics_.find(key);
  if (it == metrics_.end()) {
    return std::nullopt;
  }
  return it->second;
}

std::string Candidate::describeParameters() const {
  if (parameters_.empty()) {
    return "(defaults)";
  }
  std::ostringstream out;
  bool first = true;
  for (const auto& entry : parameters_) {
    if (!first) {
      out << ", ";
    }
    out << entry.first << '=' << entry.second;
    first = false;
  }
  return out.str();
}

ValidationReport validateCandidates(const std::vector<Candidate>& candidates,
                                    const ScoringConfig& config) {
  ValidationReport report;
  const std::vector<std::string> required = config.requiredMetricKeys();

  for (const Candidate& candidate : candidates) {
    if (!candidate.succeeded()) {
      report.rejected.push_back(
          {candidate.id(), "run status is '" + candidate.status() + "'", {}});
      continue;
    }

    std::vector<std::string> missing;
    for (const std::string& key : required) {
      if (!candidate.hasMetric(key)) {
        missing.push_back(key);
      }
    }
    if (!missing.empty()) {
      report.rejected.push_back(
          {candidate.id(), "missing required metric(s)", std::move(missing)});
      continue;
    }
    report.usable.push_back(candidate);
  }
  return report;
}

std::vector<Candidate> loadCandidatesFromJsonFile(const std::string& path) {
  const JsonValue root = parseJsonFile(path);
  const JsonValue* experiments = root.find("experiments");
  if (experiments == nullptr || !experiments->isArray()) {
    throw std::runtime_error("metrics JSON has no 'experiments' array: " + path);
  }

  std::vector<Candidate> candidates;
  candidates.reserve(experiments->size());

  for (const JsonValue& node : experiments->items()) {
    if (!node.isObject()) {
      throw std::runtime_error("each entry in 'experiments' must be an object");
    }
    const JsonValue* id = node.find("experiment_id");
    if (id == nullptr || !id->isString()) {
      throw std::runtime_error("an experiment entry is missing 'experiment_id'");
    }

    Candidate candidate(id->asString(), node.stringOr("status", "unknown"));

    if (const JsonValue* variables = node.find("variables");
        variables != nullptr && variables->isObject()) {
      for (const JsonValue::Member& member : variables->members()) {
        candidate.setParameter(member.first, member.second.isString()
                                                 ? member.second.asString()
                                                 : std::to_string(member.second.asNumber()));
      }
    }

    if (const JsonValue* metrics = node.find("metrics");
        metrics != nullptr && metrics->isObject()) {
      for (const JsonValue::Member& member : metrics->members()) {
        if (member.second.isNumber()) {
          candidate.setMetric(member.first, member.second.asNumber());
        }
      }
    }
    candidates.push_back(std::move(candidate));
  }
  return candidates;
}

std::vector<Candidate> loadCandidatesFromCsvFile(const std::string& path) {
  const CsvTable table = CsvTable::parseFile(path);
  if (!table.hasColumn("experiment_id")) {
    throw std::runtime_error("metrics CSV has no 'experiment_id' column: " + path);
  }

  std::vector<Candidate> candidates;
  candidates.reserve(table.size());

  for (const CsvRow& row : table.rows()) {
    const std::optional<std::string> id = row.get("experiment_id");
    if (!id.has_value() || id->empty()) {
      continue;
    }
    Candidate candidate(*id, row.get("status").value_or("unknown"));

    for (const std::string& column : table.header()) {
      if (column == "experiment_id" || column == "status") {
        continue;
      }
      const std::optional<std::string> raw = row.get(column);
      if (!raw.has_value() || raw->empty()) {
        continue;  // empty cell == not measured
      }
      if (column.rfind(kParamPrefix, 0) == 0) {
        candidate.setParameter(column.substr(std::string(kParamPrefix).size()), *raw);
        continue;
      }
      if (const std::optional<double> value = parseNumber(*raw); value.has_value()) {
        candidate.setMetric(column, *value);
      }
    }
    candidates.push_back(std::move(candidate));
  }
  return candidates;
}

std::vector<Candidate> loadCandidates(const std::string& path) {
  const std::string lowered = toLower(path);
  if (endsWith(lowered, ".json")) {
    return loadCandidatesFromJsonFile(path);
  }
  if (endsWith(lowered, ".csv")) {
    return loadCandidatesFromCsvFile(path);
  }
  throw std::runtime_error("unrecognised metrics file extension (want .json or .csv): " +
                           path);
}

}  // namespace pdo
