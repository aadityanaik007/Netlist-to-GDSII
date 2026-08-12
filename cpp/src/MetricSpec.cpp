#include "pdo/MetricSpec.hpp"

#include <algorithm>
#include <cmath>

#include "pdo/Json.hpp"

namespace pdo {

std::string toString(Direction direction) {
  return direction == Direction::LowerIsBetter ? "lower_is_better" : "higher_is_better";
}

Direction directionFromString(const std::string& text) {
  if (text == "lower_is_better" || text == "lower" || text == "min") {
    return Direction::LowerIsBetter;
  }
  if (text == "higher_is_better" || text == "higher" || text == "max") {
    return Direction::HigherIsBetter;
  }
  throw ConfigError("unknown metric direction: '" + text +
                    "' (expected lower_is_better or higher_is_better)");
}

ScoringConfig ScoringConfig::defaults() {
  ScoringConfig config;

  config.groups_ = {
      {"timing", 0.45,
       "Does the chip run at the required clock speed? A design that misses "
       "timing is not shippable, so this dominates."},
      {"congestion", 0.20,
       "Is there enough room for the router to physically fit all the wires?"},
      {"wirelength", 0.18,
       "Total length of routed metal. Shorter wires mean less delay and less "
       "switching power."},
      {"runtime", 0.12,
       "How long the tool took. Matters for design-team iteration speed, not "
       "for the manufactured chip."},
      {"ppa", 0.05,
       "Power and area -- the classic PPA axes not already covered by timing."},
  };

  config.metrics_ = {
      {"wns_ns", "WNS(ns)", "timing", Direction::HigherIsBetter, 0.45, true,
       "Worst Negative Slack is the single worst timing path. It is <= 0 when a "
       "path is too slow, and 0 or positive when timing is met. Larger (closer "
       "to or above zero) is better."},
      {"tns_ns", "TNS(ns)", "timing", Direction::HigherIsBetter, 0.35, true,
       "Total Negative Slack sums the violation of every failing endpoint. It "
       "shows how widespread the problem is, not just how bad the worst path "
       "is. It is <= 0, so larger (closer to zero) is better."},
      {"setup_violations", "setupV", "timing", Direction::LowerIsBetter, 0.20, false,
       "Count of endpoints failing setup (data arrives too late). A secondary "
       "view of what WNS and TNS already measure, so it carries less weight "
       "than they do. Fewer is better; zero is required to ship."},

      {"congestion_total_usage_pct", "cong%", "congestion", Direction::LowerIsBetter, 0.60,
       true,
       "Percentage of available routing tracks the global router consumed. "
       "Lower leaves headroom for detailed routing and late engineering "
       "changes."},
      {"congestion_overflow_total", "ovfl", "congestion", Direction::LowerIsBetter, 0.40,
       false,
       "Number of routing tiles demanding more wiring tracks than physically "
       "exist. Any overflow above zero means the router is being asked for the "
       "impossible somewhere, so lower is better."},

      {"detailed_route_wirelength_um", "WL(um)", "wirelength", Direction::LowerIsBetter,
       1.00, true,
       "Total length of metal actually routed after detailed routing. Shorter "
       "wires charge less capacitance, so they are faster and burn less "
       "dynamic power. Lower is better."},

      {"runtime_total_s", "time(s)", "runtime", Direction::LowerIsBetter, 1.00, true,
       "End-to-end wall-clock time for the flow. Lower is better purely for "
       "engineering iteration speed -- it has no effect on the fabricated "
       "chip."},

      {"power_total_w", "power(W)", "ppa", Direction::LowerIsBetter, 0.60, false,
       "Total estimated power (internal + switching + leakage). Lower is "
       "better: less heat, longer battery life."},
      {"design_area_um2", "area(um2)", "ppa", Direction::LowerIsBetter, 0.40, false,
       "Silicon area occupied by cells. Smaller area means more dies per wafer, "
       "so lower is better -- but pushing it too far causes congestion, which "
       "is exactly the tradeoff this project measures."},
  };

  // Reported for context, never scored. Utilization in particular is a design
  // *input* as much as an outcome, so folding it into the score would double
  // count the very knob being swept.
  config.informational_ = {
      {"achieved_utilization_pct", "util%", "info", Direction::HigherIsBetter, 0.0, false,
       "Fraction of the core area filled with cells. Reported, not scored: it "
       "is the swept parameter's direct consequence, and its effects already "
       "appear via congestion, wirelength and area."},
      {"drc_violations", "DRC", "info", Direction::LowerIsBetter, 0.0, false,
       "Design Rule Check violations left after routing. Reported separately "
       "because any non-zero value makes a design unmanufacturable -- that is a "
       "pass/fail gate, not something to trade off against runtime."},
      {"hold_violations", "holdV", "info", Direction::LowerIsBetter, 0.0, false,
       "Count of endpoints where data arrives too early and races the clock. "
       "Reported, not scored, for the same reason as DRC: a hold violation "
       "breaks the chip at ANY clock frequency -- you cannot slow the clock to "
       "fix it -- so it is a pass/fail gate rather than something to trade off "
       "against wirelength or runtime. A correctly configured flow repairs hold "
       "and reports zero, which is exactly why scoring it wasted weight on a "
       "metric that never varied."},
      {"fmax_mhz", "fmax(MHz)", "info", Direction::HigherIsBetter, 0.0, false,
       "Maximum frequency implied by the critical path. Reported because it is "
       "the intuitive reading of timing, but it is a restatement of WNS and "
       "would double count if scored."},
      {"place_density_effective", "dens(eff)", "info", Direction::HigherIsBetter, 0.0,
       false,
       "The placement density OpenROAD actually used, which may be higher than "
       "requested if the request was infeasible. Reported so that experiments "
       "whose density was clamped are visible rather than looking like "
       "independent data points."},
      {"reached_gdsii", "GDS", "info", Direction::HigherIsBetter, 0.0, false,
       "1 when the flow produced a final GDSII layout."},
  };

  return config;
}

namespace {

MetricSpec metricFromJson(const JsonValue& node, bool defaultRequired) {
  if (!node.isObject()) {
    throw ConfigError("each entry in 'metrics' must be an object");
  }
  const JsonValue* key = node.find("key");
  if (key == nullptr || !key->isString() || key->asString().empty()) {
    throw ConfigError("metric entry is missing a non-empty 'key'");
  }

  MetricSpec spec;
  spec.key = key->asString();
  spec.label = node.stringOr("label", spec.key);
  spec.group = node.stringOr("group", "");
  spec.direction = directionFromString(node.stringOr("direction", "lower_is_better"));
  spec.share = node.numberOr("share", 1.0);
  spec.rationale = node.stringOr("rationale", "");

  const JsonValue* required = node.find("required");
  spec.required = (required != nullptr && required->isBool()) ? required->asBool()
                                                             : defaultRequired;
  if (spec.share < 0.0) {
    throw ConfigError("metric '" + spec.key + "' has a negative share");
  }
  return spec;
}

}  // namespace

ScoringConfig ScoringConfig::fromJson(const JsonValue& root) {
  if (!root.isObject()) {
    throw ConfigError("weights config must be a JSON object");
  }

  ScoringConfig config;

  const JsonValue* groups = root.find("groups");
  if (groups == nullptr || !groups->isObject() || groups->size() == 0) {
    throw ConfigError("weights config needs a non-empty 'groups' object");
  }
  for (const JsonValue::Member& member : groups->members()) {
    MetricGroup group;
    group.name = member.first;
    if (member.second.isNumber()) {
      group.weight = member.second.asNumber();
    } else if (member.second.isObject()) {
      group.weight = member.second.numberOr("weight", 0.0);
      group.description = member.second.stringOr("description", "");
    } else {
      throw ConfigError("group '" + member.first + "' must be a number or an object");
    }
    if (group.weight < 0.0) {
      throw ConfigError("group '" + group.name + "' has a negative weight");
    }
    config.groups_.push_back(std::move(group));
  }

  const JsonValue* metrics = root.find("metrics");
  if (metrics == nullptr || !metrics->isArray() || metrics->size() == 0) {
    throw ConfigError("weights config needs a non-empty 'metrics' array");
  }
  for (const JsonValue& node : metrics->items()) {
    config.metrics_.push_back(metricFromJson(node, /*defaultRequired=*/true));
  }

  const JsonValue* informational = root.find("informational");
  if (informational != nullptr && informational->isArray()) {
    for (const JsonValue& node : informational->items()) {
      MetricSpec spec = metricFromJson(node, /*defaultRequired=*/false);
      spec.group = "info";
      spec.share = 0.0;
      spec.required = false;
      config.informational_.push_back(std::move(spec));
    }
  }

  config.validate();
  return config;
}

ScoringConfig ScoringConfig::fromFile(const std::string& path) {
  return fromJson(parseJsonFile(path));
}

void ScoringConfig::validate() const {
  if (groups_.empty()) {
    throw ConfigError("scoring config has no metric groups");
  }
  if (metrics_.empty()) {
    throw ConfigError("scoring config has no metrics");
  }
  if (totalGroupWeight() <= 0.0) {
    throw ConfigError("all group weights are zero; nothing could be ranked");
  }

  for (const MetricSpec& metric : metrics_) {
    const bool known = std::any_of(
        groups_.begin(), groups_.end(),
        [&metric](const MetricGroup& group) { return group.name == metric.group; });
    if (!known) {
      throw ConfigError("metric '" + metric.key + "' references unknown group '" +
                        metric.group + "'");
    }
  }

  for (const MetricGroup& group : groups_) {
    if (group.weight > 0.0 && groupShareTotal(group.name) <= 0.0) {
      throw ConfigError("group '" + group.name +
                        "' has weight but no metrics with a positive share");
    }
  }

  // Duplicate keys would silently double-count a metric.
  for (std::size_t i = 0; i < metrics_.size(); ++i) {
    for (std::size_t j = i + 1; j < metrics_.size(); ++j) {
      if (metrics_[i].key == metrics_[j].key) {
        throw ConfigError("metric '" + metrics_[i].key + "' is defined twice");
      }
    }
  }
}

double ScoringConfig::groupWeight(const std::string& name) const {
  const auto it = std::find_if(
      groups_.begin(), groups_.end(),
      [&name](const MetricGroup& group) { return group.name == name; });
  return it == groups_.end() ? 0.0 : it->weight;
}

double ScoringConfig::groupShareTotal(const std::string& name) const {
  double total = 0.0;
  for (const MetricSpec& metric : metrics_) {
    if (metric.group == name) {
      total += metric.share;
    }
  }
  return total;
}

double ScoringConfig::totalGroupWeight() const {
  double total = 0.0;
  for (const MetricGroup& group : groups_) {
    total += group.weight;
  }
  return total;
}

double ScoringConfig::effectiveWeight(const MetricSpec& metric) const {
  const double groupTotal = totalGroupWeight();
  if (groupTotal <= 0.0) {
    return 0.0;
  }
  const double shareTotal = groupShareTotal(metric.group);
  if (shareTotal <= 0.0) {
    return 0.0;
  }
  return (groupWeight(metric.group) / groupTotal) * (metric.share / shareTotal);
}

std::vector<std::string> ScoringConfig::requiredMetricKeys() const {
  std::vector<std::string> keys;
  for (const MetricSpec& metric : metrics_) {
    if (metric.required) {
      keys.push_back(metric.key);
    }
  }
  return keys;
}

}  // namespace pdo
