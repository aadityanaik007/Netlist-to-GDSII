// Tests for the scoring model, normalisation and ranking -- the decision logic.

#include <algorithm>
#include <string>
#include <vector>

#include "TestFramework.hpp"
#include "pdo/Candidate.hpp"
#include "pdo/Json.hpp"
#include "pdo/MetricSpec.hpp"
#include "pdo/Normalizer.hpp"
#include "pdo/Ranker.hpp"

using pdo::Candidate;
using pdo::ConfigError;
using pdo::Direction;
using pdo::MetricSpec;
using pdo::Normalizer;
using pdo::Ranker;
using pdo::ScoringConfig;

namespace {

/// A deliberately tiny two-metric model so expected scores can be worked out by
/// hand: timing 75%, wirelength 25%.
ScoringConfig tinyConfig() {
  return ScoringConfig::fromJson(pdo::parseJson(R"({
    "groups": { "timing": 0.75, "wirelength": 0.25 },
    "metrics": [
      {"key": "wns_ns", "group": "timing", "direction": "higher_is_better", "share": 1.0},
      {"key": "wl_um",  "group": "wirelength", "direction": "lower_is_better", "share": 1.0}
    ]
  })"));
}

Candidate make(const std::string& id, double wns, double wl) {
  Candidate candidate(id, "success");
  candidate.setMetric("wns_ns", wns);
  candidate.setMetric("wl_um", wl);
  return candidate;
}

}  // namespace

// --- config ---------------------------------------------------------------

TEST_CASE("built-in defaults are self-consistent") {
  const ScoringConfig config = ScoringConfig::defaults();
  config.validate();  // must not throw

  double total = 0.0;
  for (const MetricSpec& metric : config.metrics()) {
    total += config.effectiveWeight(metric);
  }
  CHECK_NEAR(total, 1.0, 1e-9);
}

TEST_CASE("every default metric documents its direction") {
  for (const MetricSpec& metric : pdo::ScoringConfig::defaults().metrics()) {
    CHECK(!metric.rationale.empty());
    CHECK(!metric.label.empty());
  }
}

#ifdef PDO_REPO_ROOT
TEST_CASE("configs/weights.json matches the built-in defaults") {
  // The scoring model is written twice -- once here in C++ so the tool works
  // with no config file, and once in configs/weights.json so it can be
  // re-prioritised. Duplication invites drift, so this pins them together: any
  // change to one without the other fails here.
  const std::string path = std::string(PDO_REPO_ROOT) + "/configs/weights.json";

  ScoringConfig fromFile;
  try {
    fromFile = ScoringConfig::fromFile(path);
  } catch (const std::exception& error) {
    PDO_FAIL(std::string("could not load ") + path + ": " + error.what());
  }
  const ScoringConfig builtIn = ScoringConfig::defaults();

  CHECK_EQ(fromFile.metrics().size(), builtIn.metrics().size());
  for (const MetricSpec& expected : builtIn.metrics()) {
    const auto found = std::find_if(
        fromFile.metrics().begin(), fromFile.metrics().end(),
        [&expected](const MetricSpec& m) { return m.key == expected.key; });
    if (found == fromFile.metrics().end()) {
      PDO_FAIL("configs/weights.json is missing scored metric '" + expected.key + "'");
    }
    CHECK(found->direction == expected.direction);
    CHECK_NEAR(fromFile.effectiveWeight(*found), builtIn.effectiveWeight(expected), 1e-9);
  }

  // Informational metrics must match too, or the comparison table differs
  // depending on whether --weights was passed.
  CHECK_EQ(fromFile.informational().size(), builtIn.informational().size());
}
#endif

TEST_CASE("hold violations are reported, not scored") {
  // A hold violation breaks the chip at any clock frequency, so it is a
  // pass/fail gate like DRC rather than something to trade against runtime.
  const ScoringConfig config = ScoringConfig::defaults();
  const auto scored = std::find_if(
      config.metrics().begin(), config.metrics().end(),
      [](const MetricSpec& m) { return m.key == "hold_violations"; });
  CHECK(scored == config.metrics().end());

  const auto reported = std::find_if(
      config.informational().begin(), config.informational().end(),
      [](const MetricSpec& m) { return m.key == "hold_violations"; });
  CHECK(reported != config.informational().end());
}

TEST_CASE("weights are normalised, so any scale works") {
  // 45/20 expressed as percentages must behave exactly like 0.45/0.20.
  const ScoringConfig a = ScoringConfig::fromJson(pdo::parseJson(R"({
    "groups": {"timing": 75, "wirelength": 25},
    "metrics": [
      {"key": "wns_ns", "group": "timing", "direction": "higher_is_better"},
      {"key": "wl_um", "group": "wirelength", "direction": "lower_is_better"}
    ]})"));
  const ScoringConfig b = tinyConfig();
  CHECK_NEAR(a.effectiveWeight(a.metrics()[0]), b.effectiveWeight(b.metrics()[0]), 1e-12);
}

TEST_CASE("rejects malformed scoring configs") {
  const auto build = [](const char* text) {
    return ScoringConfig::fromJson(pdo::parseJson(text));
  };
  CHECK_THROWS_AS(build(R"({"metrics": []})"), ConfigError);            // no groups
  CHECK_THROWS_AS(build(R"({"groups": {"t": 1}})"), ConfigError);       // no metrics
  CHECK_THROWS_AS(build(R"({"groups": {"t": 1}, "metrics": [{"key":"a","group":"nope"}]})"),
                  ConfigError);                                        // unknown group
  CHECK_THROWS_AS(build(R"({"groups": {"t": -1}, "metrics": [{"key":"a","group":"t"}]})"),
                  ConfigError);                                        // negative weight
  CHECK_THROWS_AS(build(R"({"groups": {"t": 0}, "metrics": [{"key":"a","group":"t"}]})"),
                  ConfigError);                                        // all-zero weights
  CHECK_THROWS_AS(
      build(R"({"groups":{"t":1},"metrics":[{"key":"a","group":"t"},{"key":"a","group":"t"}]})"),
      ConfigError);                                                    // duplicate key
  CHECK_THROWS_AS(
      build(R"({"groups":{"t":1},"metrics":[{"key":"a","group":"t","direction":"sideways"}]})"),
      ConfigError);                                                    // bad direction
  CHECK_THROWS_AS(build(R"({"groups":{"t":1},"metrics":[{"group":"t"}]})"),
                  ConfigError);                                        // missing key
}

// --- normalisation ---------------------------------------------------------

TEST_CASE("lower-is-better maps the smallest value to 1.0") {
  const ScoringConfig config = tinyConfig();
  const std::vector<Candidate> candidates = {make("a", 0.0, 100.0), make("b", 0.0, 200.0)};
  const Normalizer normalizer(candidates, config);

  const MetricSpec& wl = config.metrics()[1];
  CHECK_EQ(wl.key, std::string("wl_um"));
  CHECK_NEAR(normalizer.normalize(wl, 100.0), 1.0, 1e-12);
  CHECK_NEAR(normalizer.normalize(wl, 200.0), 0.0, 1e-12);
  CHECK_NEAR(normalizer.normalize(wl, 150.0), 0.5, 1e-12);
}

TEST_CASE("higher-is-better maps the largest value to 1.0") {
  const ScoringConfig config = tinyConfig();
  // WNS is negative when timing fails; -0.1 is better than -0.5.
  const std::vector<Candidate> candidates = {make("a", -0.5, 1.0), make("b", -0.1, 1.0)};
  const Normalizer normalizer(candidates, config);

  const MetricSpec& wns = config.metrics()[0];
  CHECK_NEAR(normalizer.normalize(wns, -0.1), 1.0, 1e-12);
  CHECK_NEAR(normalizer.normalize(wns, -0.5), 0.0, 1e-12);
}

TEST_CASE("identical values across candidates score 1.0 and cannot break ties") {
  const ScoringConfig config = tinyConfig();
  const std::vector<Candidate> candidates = {make("a", 0.0, 50.0), make("b", 0.0, 50.0)};
  const Normalizer normalizer(candidates, config);
  CHECK(normalizer.range("wl_um")->degenerate());
  CHECK_NEAR(normalizer.normalize(config.metrics()[1], 50.0), 1.0, 1e-12);
}

TEST_CASE("a metric no candidate reported has no range") {
  const ScoringConfig config = tinyConfig();
  std::vector<Candidate> candidates;
  Candidate only("a", "success");
  only.setMetric("wns_ns", 0.0);
  candidates.push_back(only);
  const Normalizer normalizer(candidates, config);
  CHECK(normalizer.range("wl_um") == nullptr);
}

TEST_CASE("values outside the observed range are clamped") {
  const ScoringConfig config = tinyConfig();
  const std::vector<Candidate> candidates = {make("a", 0.0, 100.0), make("b", 0.0, 200.0)};
  const Normalizer normalizer(candidates, config);
  CHECK_NEAR(normalizer.normalize(config.metrics()[1], 20.0), 1.0, 1e-12);
  CHECK_NEAR(normalizer.normalize(config.metrics()[1], 900.0), 0.0, 1e-12);
}

// --- ranking ---------------------------------------------------------------

TEST_CASE("ranks by weighted score, timing dominating") {
  // "good_timing" is worst on wirelength but best on WNS. With timing at 75%
  // it must still win.
  const Ranker ranker(tinyConfig());
  const std::vector<Candidate> candidates = {
      make("good_timing", 0.0, 200.0),
      make("short_wires", -1.0, 100.0),
  };
  const auto ranked = ranker.rank(candidates);
  CHECK_EQ(ranked.size(), std::size_t(2));
  CHECK_EQ(ranked[0].candidate.id(), std::string("good_timing"));
  CHECK_EQ(ranked[0].rank, 1);
  CHECK_EQ(ranked[1].rank, 2);
  // 0.75*1 + 0.25*0 = 0.75
  CHECK_NEAR(ranked[0].score, 0.75, 1e-9);
  CHECK_NEAR(ranked[1].score, 0.25, 1e-9);
}

TEST_CASE("flipping the weights flips the winner") {
  const ScoringConfig config = ScoringConfig::fromJson(pdo::parseJson(R"({
    "groups": { "timing": 0.1, "wirelength": 0.9 },
    "metrics": [
      {"key": "wns_ns", "group": "timing", "direction": "higher_is_better"},
      {"key": "wl_um",  "group": "wirelength", "direction": "lower_is_better"}
    ]})"));
  const auto ranked = Ranker(config).rank(
      {make("good_timing", 0.0, 200.0), make("short_wires", -1.0, 100.0)});
  CHECK_EQ(ranked[0].candidate.id(), std::string("short_wires"));
}

TEST_CASE("score breakdown sums back to the score") {
  const Ranker ranker(tinyConfig());
  const auto ranked = ranker.rank({make("a", 0.0, 100.0), make("b", -1.0, 200.0)});
  for (const auto& entry : ranked) {
    double sum = 0.0;
    for (const auto& term : entry.terms) {
      sum += term.contribution;
    }
    CHECK_NEAR(sum / entry.weightCovered, entry.score, 1e-9);
  }
}

TEST_CASE("ties share a rank and order deterministically") {
  const Ranker ranker(tinyConfig());
  const auto ranked = ranker.rank({make("zebra", 0.0, 10.0), make("alpha", 0.0, 10.0)});
  CHECK_EQ(ranked[0].rank, 1);
  CHECK_EQ(ranked[1].rank, 1);
  CHECK_EQ(ranked[0].candidate.id(), std::string("alpha"));  // tie-break by id
}

TEST_CASE("a missing optional metric renormalises instead of scoring zero") {
  const ScoringConfig config = tinyConfig();
  Candidate partial("partial", "success");
  partial.setMetric("wns_ns", 0.0);  // best WNS, no wirelength at all

  Candidate full = make("full", -1.0, 100.0);  // worst WNS, best wirelength

  const auto ranked = Ranker(config).rank({partial, full});
  const auto& partialEntry =
      ranked[0].candidate.id() == "partial" ? ranked[0] : ranked[1];

  // Only the timing weight applied, so coverage is 0.75, and the score is the
  // timing score alone rather than being dragged to 0 by the absent metric.
  CHECK_NEAR(partialEntry.weightCovered, 0.75, 1e-9);
  CHECK_NEAR(partialEntry.score, 1.0, 1e-9);
}

TEST_CASE("ranking an empty set yields an empty result") {
  CHECK_EQ(Ranker(tinyConfig()).rank({}).size(), std::size_t(0));
}

// --- validation ------------------------------------------------------------

TEST_CASE("rejects failed runs and records missing metrics") {
  const ScoringConfig config = ScoringConfig::defaults();
  std::vector<Candidate> candidates;

  Candidate failed("crashed", "failed");
  candidates.push_back(failed);

  Candidate incomplete("partial", "success");
  incomplete.setMetric("wns_ns", 0.0);  // required tns/wirelength/congestion absent
  candidates.push_back(incomplete);

  const auto report = pdo::validateCandidates(candidates, config);
  CHECK_EQ(report.usable.size(), std::size_t(0));
  CHECK_EQ(report.rejected.size(), std::size_t(2));
  CHECK(report.rejected[0].missingMetrics.empty());     // rejected on status
  CHECK(!report.rejected[1].missingMetrics.empty());    // rejected on metrics
}

TEST_CASE("accepts a run carrying every required metric") {
  const ScoringConfig config = ScoringConfig::defaults();
  Candidate good("ok", "success");
  for (const std::string& key : config.requiredMetricKeys()) {
    good.setMetric(key, 1.0);
  }
  const auto report = pdo::validateCandidates({good}, config);
  CHECK_EQ(report.usable.size(), std::size_t(1));
  CHECK_EQ(report.rejected.size(), std::size_t(0));
}

PDO_TEST_MAIN("scoring")
