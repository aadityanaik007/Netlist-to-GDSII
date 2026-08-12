// pd_analyzer -- rank physical-design configurations by measured QoR.
//
// Reads the metrics file produced by `scripts/collect_metrics.py`, validates
// that each candidate carries the metrics needed to judge it, normalises those
// metrics onto a common scale, applies configurable weights, and prints a
// ranked comparison.
//
// This program does no physical design. Every number it consumes was measured
// by OpenROAD and OpenSTA; the contribution here is the comparison and
// selection logic.

#include <exception>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

#include "pdo/Candidate.hpp"
#include "pdo/Json.hpp"
#include "pdo/MetricSpec.hpp"
#include "pdo/Normalizer.hpp"
#include "pdo/Ranker.hpp"
#include "pdo/Table.hpp"

namespace {

struct Options {
  std::string metricsPath;
  std::string weightsPath;
  std::string jsonOut;
  bool explain = false;
  bool showHelp = false;
  std::size_t top = 0;  // 0 == show all
};

void printUsage(const char* program) {
  std::cout
      << "Usage: " << program << " --metrics <file.json|file.csv> [options]\n\n"
      << "Rank physical-design configurations on measured timing, congestion,\n"
      << "wirelength, runtime and PPA metrics.\n\n"
      << "Options:\n"
      << "  --metrics <path>   Metrics produced by scripts/collect_metrics.py (required)\n"
      << "  --weights <path>   JSON scoring config. Defaults to the built-in model.\n"
      << "  --explain          Show metric directions, weights, and the winner's\n"
      << "                     score breakdown.\n"
      << "  --top <n>          Only print the best n candidates.\n"
      << "  --json <path>      Also write the ranking as JSON.\n"
      << "  -h, --help         This message.\n";
}

bool parseArgs(int argc, char** argv, Options& options, std::string& error) {
  for (int i = 1; i < argc; ++i) {
    const std::string arg = argv[i];
    const auto needValue = [&](std::string& target) {
      if (i + 1 >= argc) {
        error = arg + " requires a value";
        return false;
      }
      target = argv[++i];
      return true;
    };

    if (arg == "-h" || arg == "--help") {
      options.showHelp = true;
      return true;
    }
    if (arg == "--explain") {
      options.explain = true;
    } else if (arg == "--metrics") {
      if (!needValue(options.metricsPath)) return false;
    } else if (arg == "--weights") {
      if (!needValue(options.weightsPath)) return false;
    } else if (arg == "--json") {
      if (!needValue(options.jsonOut)) return false;
    } else if (arg == "--top") {
      std::string value;
      if (!needValue(value)) return false;
      try {
        options.top = static_cast<std::size_t>(std::stoul(value));
      } catch (const std::exception&) {
        error = "--top expects a positive integer, got '" + value + "'";
        return false;
      }
    } else {
      error = "unknown argument: " + arg;
      return false;
    }
  }
  if (options.metricsPath.empty()) {
    error = "--metrics is required";
    return false;
  }
  return true;
}

/// Wide side-by-side comparison of the raw measured values.
void printComparisonTable(const std::vector<pdo::RankedCandidate>& ranked,
                          const pdo::ScoringConfig& config) {
  pdo::TextTable table;
  table.addColumn("rank", pdo::Align::Right);
  table.addColumn("configuration");
  table.addColumn("score", pdo::Align::Right);

  std::vector<pdo::MetricSpec> columns = config.metrics();
  for (const pdo::MetricSpec& metric : config.informational()) {
    columns.push_back(metric);
  }
  for (const pdo::MetricSpec& metric : columns) {
    table.addColumn(metric.label, pdo::Align::Right);
  }

  for (const pdo::RankedCandidate& entry : ranked) {
    std::vector<std::string> row;
    row.push_back(std::to_string(entry.rank));
    row.push_back(entry.candidate.id());
    row.push_back(pdo::formatNumber(entry.score, 4));
    for (const pdo::MetricSpec& metric : columns) {
      const auto value = entry.candidate.metric(metric.key);
      // Very small magnitudes (power in watts) need more precision than counts.
      int decimals = 2;
      if (!value.has_value()) {
        decimals = 0;
      } else if (metric.key == "power_total_w") {
        decimals = 6;
      } else if (metric.key.find("violation") != std::string::npos ||
                 metric.key == "reached_gdsii" || metric.key == "drc_violations" ||
                 metric.key == "congestion_overflow_total") {
        decimals = 0;
      } else if (metric.key.find("wirelength") != std::string::npos ||
                 metric.key.find("area") != std::string::npos) {
        decimals = 0;
      } else if (metric.key == "wns_ns" || metric.key == "tns_ns") {
        decimals = 4;
      }
      row.push_back(pdo::formatOptional(value.has_value(), value.value_or(0.0), decimals));
    }
    table.addRow(std::move(row));
  }
  std::cout << table.render();
}

void printParameters(const std::vector<pdo::RankedCandidate>& ranked) {
  pdo::TextTable table;
  table.addColumn("rank", pdo::Align::Right);
  table.addColumn("configuration");
  table.addColumn("parameters");
  for (const pdo::RankedCandidate& entry : ranked) {
    table.addRow({std::to_string(entry.rank), entry.candidate.id(),
                  entry.candidate.describeParameters()});
  }
  std::cout << table.render();
}

void printWeightModel(const pdo::ScoringConfig& config) {
  std::cout << "\nScoring model\n=============\n";

  pdo::TextTable groups;
  groups.addColumn("group");
  groups.addColumn("weight", pdo::Align::Right);
  groups.addColumn("meaning");
  double total = 0.0;
  for (const pdo::MetricGroup& group : config.groups()) {
    total += group.weight;
  }
  for (const pdo::MetricGroup& group : config.groups()) {
    const double share = total > 0.0 ? group.weight / total : 0.0;
    groups.addRow({group.name, pdo::formatNumber(share * 100.0, 1) + "%", group.description});
  }
  std::cout << groups.render();

  std::cout << "\nMetric directions\n=================\n";
  pdo::TextTable metrics;
  metrics.addColumn("metric");
  metrics.addColumn("direction");
  metrics.addColumn("weight", pdo::Align::Right);
  metrics.addColumn("why");
  for (const pdo::MetricSpec& metric : config.metrics()) {
    metrics.addRow({metric.key, pdo::toString(metric.direction),
                    pdo::formatNumber(config.effectiveWeight(metric) * 100.0, 1) + "%",
                    metric.rationale});
  }
  for (const pdo::MetricSpec& metric : config.informational()) {
    metrics.addRow({metric.key, pdo::toString(metric.direction), "reported", metric.rationale});
  }
  std::cout << metrics.render();
}

void printBreakdown(const pdo::RankedCandidate& entry) {
  std::cout << "\nScore breakdown for " << entry.candidate.id() << "\n";
  std::cout << std::string(22 + entry.candidate.id().size(), '=') << "\n";
  pdo::TextTable table;
  table.addColumn("metric");
  table.addColumn("raw", pdo::Align::Right);
  table.addColumn("normalized", pdo::Align::Right);
  table.addColumn("weight", pdo::Align::Right);
  table.addColumn("contribution", pdo::Align::Right);
  for (const pdo::ScoreTerm& term : entry.terms) {
    table.addRow({term.metricKey,
                  term.present ? pdo::formatNumber(term.raw, 4) : "-",
                  term.present ? pdo::formatNumber(term.normalized, 4) : "-",
                  pdo::formatNumber(term.weight, 4),
                  term.present ? pdo::formatNumber(term.contribution, 4) : "-"});
  }
  table.addSeparator();
  table.addRow({"TOTAL", "", "", pdo::formatNumber(entry.weightCovered, 4),
                pdo::formatNumber(entry.score * entry.weightCovered, 4)});
  std::cout << table.render();
  std::cout << "final score = " << pdo::formatNumber(entry.score, 6)
            << "  (contributions / weight covered)\n";
}

void printRanges(const pdo::Normalizer& normalizer, const pdo::ScoringConfig& config) {
  std::cout << "\nObserved metric ranges (normalisation basis)\n"
            << "===========================================\n";
  pdo::TextTable table;
  table.addColumn("metric");
  table.addColumn("min", pdo::Align::Right);
  table.addColumn("max", pdo::Align::Right);
  table.addColumn("n", pdo::Align::Right);
  table.addColumn("note");
  for (const pdo::MetricSpec& metric : config.metrics()) {
    const pdo::MetricRange* range = normalizer.range(metric.key);
    if (range == nullptr) {
      table.addRow({metric.key, "-", "-", "0", "not reported by any candidate"});
      continue;
    }
    table.addRow({metric.key, pdo::formatNumber(range->min, 4),
                  pdo::formatNumber(range->max, 4), std::to_string(range->count),
                  range->degenerate() ? "identical across candidates -> no influence" : ""});
  }
  std::cout << table.render();
}

std::string jsonEscape(const std::string& text) {
  std::string out;
  out.reserve(text.size() + 8);
  for (const char c : text) {
    switch (c) {
      case '"': out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\n': out += "\\n"; break;
      case '\r': out += "\\r"; break;
      case '\t': out += "\\t"; break;
      default: out.push_back(c);
    }
  }
  return out;
}

bool writeRankingJson(const std::string& path,
                      const std::vector<pdo::RankedCandidate>& ranked) {
  std::ofstream out(path);
  if (!out) {
    std::cerr << "error: cannot write " << path << "\n";
    return false;
  }
  out << "{\n  \"schema\": \"pdo.ranking/1\",\n  \"ranking\": [\n";
  for (std::size_t i = 0; i < ranked.size(); ++i) {
    const pdo::RankedCandidate& entry = ranked[i];
    out << "    {\n"
        << "      \"rank\": " << entry.rank << ",\n"
        << "      \"experiment_id\": \"" << jsonEscape(entry.candidate.id()) << "\",\n"
        << "      \"score\": " << pdo::formatNumber(entry.score, 6) << ",\n"
        << "      \"weight_covered\": " << pdo::formatNumber(entry.weightCovered, 6)
        << ",\n      \"terms\": [\n";
    for (std::size_t t = 0; t < entry.terms.size(); ++t) {
      const pdo::ScoreTerm& term = entry.terms[t];
      out << "        {\"metric\": \"" << jsonEscape(term.metricKey) << "\", \"present\": "
          << (term.present ? "true" : "false")
          << ", \"raw\": " << pdo::formatNumber(term.raw, 6)
          << ", \"normalized\": " << pdo::formatNumber(term.normalized, 6)
          << ", \"weight\": " << pdo::formatNumber(term.weight, 6)
          << ", \"contribution\": " << pdo::formatNumber(term.contribution, 6) << "}"
          << (t + 1 < entry.terms.size() ? "," : "") << "\n";
    }
    out << "      ]\n    }" << (i + 1 < ranked.size() ? "," : "") << "\n";
  }
  out << "  ]\n}\n";
  return true;
}

}  // namespace

int main(int argc, char** argv) {
  Options options;
  std::string error;
  if (!parseArgs(argc, argv, options, error)) {
    std::cerr << "error: " << error << "\n\n";
    printUsage(argv[0]);
    return 2;
  }
  if (options.showHelp) {
    printUsage(argv[0]);
    return 0;
  }

  try {
    const pdo::ScoringConfig config = options.weightsPath.empty()
                                          ? pdo::ScoringConfig::defaults()
                                          : pdo::ScoringConfig::fromFile(options.weightsPath);

    const std::vector<pdo::Candidate> all = pdo::loadCandidates(options.metricsPath);
    if (all.empty()) {
      std::cerr << "error: no candidates found in " << options.metricsPath << "\n";
      return 1;
    }

    const pdo::ValidationReport validation = pdo::validateCandidates(all, config);

    std::cout << "Physical Design Configuration Analyzer\n"
              << "======================================\n"
              << "metrics : " << options.metricsPath << "\n"
              << "weights : "
              << (options.weightsPath.empty() ? "<built-in defaults>" : options.weightsPath)
              << "\n"
              << "loaded  : " << all.size() << " candidate(s), " << validation.usable.size()
              << " rankable, " << validation.rejected.size() << " excluded\n\n";

    if (!validation.rejected.empty()) {
      std::cout << "Excluded from ranking\n---------------------\n";
      for (const pdo::ValidationIssue& issue : validation.rejected) {
        std::cout << "  " << issue.candidateId << ": " << issue.reason;
        if (!issue.missingMetrics.empty()) {
          std::cout << " [";
          for (std::size_t i = 0; i < issue.missingMetrics.size(); ++i) {
            std::cout << (i > 0 ? ", " : "") << issue.missingMetrics[i];
          }
          std::cout << "]";
        }
        std::cout << "\n";
      }
      std::cout << "\n";
    }

    if (validation.usable.empty()) {
      std::cerr << "error: no candidate has the metrics required for ranking.\n"
                << "       Run the flow first:  python scripts/run_experiments.py\n";
      return 1;
    }

    const pdo::Ranker ranker(config);
    std::vector<pdo::RankedCandidate> ranked = ranker.rank(validation.usable);
    if (options.top > 0 && ranked.size() > options.top) {
      ranked.resize(options.top);
    }

    std::cout << "Measured results\n----------------\n";
    printComparisonTable(ranked, config);
    std::cout << "\nConfigurations\n--------------\n";
    printParameters(ranked);

    const pdo::RankedCandidate& best = ranked.front();
    std::cout << "\nBEST CONFIGURATION: " << best.candidate.id() << "\n"
              << "  parameters : " << best.candidate.describeParameters() << "\n"
              << "  score      : " << pdo::formatNumber(best.score, 6) << "\n";

    if (options.explain) {
      printWeightModel(config);
      printRanges(ranker.buildNormalizer(validation.usable), config);
      printBreakdown(best);
    } else {
      std::cout << "\n(run with --explain for metric directions, weights and the "
                   "winner's score breakdown)\n";
    }

    if (!options.jsonOut.empty()) {
      if (!writeRankingJson(options.jsonOut, ranked)) {
        return 1;
      }
      std::cout << "\nwrote ranking to " << options.jsonOut << "\n";
    }
    return 0;
  } catch (const std::exception& exception) {
    std::cerr << "error: " << exception.what() << "\n";
    return 1;
  }
}
