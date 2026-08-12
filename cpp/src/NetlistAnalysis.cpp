#include "pdo/NetlistAnalysis.hpp"

#include <algorithm>
#include <cmath>
#include <limits>

namespace pdo {
namespace {

/// Accumulates a bounding box over a set of points.
class BoundingBox {
public:
  void add(double x, double y) {
    minX_ = std::min(minX_, x);
    maxX_ = std::max(maxX_, x);
    minY_ = std::min(minY_, y);
    maxY_ = std::max(maxY_, y);
    ++count_;
  }

  std::size_t count() const noexcept { return count_; }

  double halfPerimeter() const {
    if (count_ < 2) {
      return 0.0;
    }
    return (maxX_ - minX_) + (maxY_ - minY_);
  }

private:
  double minX_ = std::numeric_limits<double>::max();
  double maxX_ = std::numeric_limits<double>::lowest();
  double minY_ = std::numeric_limits<double>::max();
  double maxY_ = std::numeric_limits<double>::lowest();
  std::size_t count_ = 0;
};

}  // namespace

double computeHpwl(const Netlist& netlist, const Net& net) {
  const std::vector<Cell>& cells = netlist.cells();
  BoundingBox box;

  if (net.hasDriver() && net.driver < cells.size() && cells[net.driver].placed) {
    box.add(cells[net.driver].x, cells[net.driver].y);
  }
  for (const CellId sink : net.sinks) {
    if (sink < cells.size() && cells[sink].placed) {
      box.add(cells[sink].x, cells[sink].y);
    }
  }
  return box.halfPerimeter();
}

NetlistStatistics analyzeNetlist(const Netlist& netlist, const AnalysisOptions& options,
                                 const DieArea& die) {
  NetlistStatistics stats;
  stats.die = die;
  const std::vector<Cell>& cells = netlist.cells();
  const std::vector<Net>& nets = netlist.nets();

  stats.cellCount = cells.size();
  stats.netCount = nets.size();
  stats.placedCells = netlist.placedCellCount();
  stats.hasGeometry = stats.placedCells > 0;

  for (const Cell& cell : cells) {
    ++stats.cellTypeHistogram[cell.type];
    stats.pinCount += cell.pins.size();
  }

  // -- fanout ---------------------------------------------------------------
  std::vector<std::size_t> fanouts;
  fanouts.reserve(nets.size());
  std::size_t fanoutSum = 0;

  std::vector<NetSummary> summaries;
  summaries.reserve(nets.size());

  for (const Net& net : nets) {
    const std::size_t fanout = net.fanout();
    ++stats.fanoutHistogram[fanout];
    fanouts.push_back(fanout);
    fanoutSum += fanout;
    stats.maxFanout = std::max(stats.maxFanout, fanout);
    if (net.connectsPort) {
      ++stats.portNetCount;
    }

    NetSummary summary;
    summary.name = net.name;
    summary.fanout = fanout;
    if (stats.hasGeometry) {
      summary.hpwlUm = computeHpwl(netlist, net);
      summary.hasGeometry = summary.hpwlUm > 0.0;
    }
    summaries.push_back(std::move(summary));
  }

  if (!nets.empty()) {
    stats.averageFanout = static_cast<double>(fanoutSum) / static_cast<double>(nets.size());
    std::vector<std::size_t> sorted = fanouts;
    const std::size_t middle = sorted.size() / 2;
    std::nth_element(sorted.begin(), sorted.begin() + middle, sorted.end());
    stats.medianFanout = sorted[middle];
  }

  // Highest-fanout nets. partial_sort is used rather than a full sort because
  // only the top N are needed: O(n log k) instead of O(n log n).
  {
    std::vector<NetSummary> byFanout = summaries;
    const std::size_t take = std::min(options.topN, byFanout.size());
    std::partial_sort(byFanout.begin(), byFanout.begin() + take, byFanout.end(),
                      [](const NetSummary& a, const NetSummary& b) {
                        if (a.fanout != b.fanout) return a.fanout > b.fanout;
                        return a.name < b.name;
                      });
    byFanout.resize(take);
    stats.highestFanoutNets = std::move(byFanout);
  }

  if (!stats.hasGeometry) {
    return stats;
  }

  // -- geometry -------------------------------------------------------------
  double hpwlSum = 0.0;
  std::size_t withGeometry = 0;
  for (const NetSummary& summary : summaries) {
    if (summary.hasGeometry) {
      hpwlSum += summary.hpwlUm;
      ++withGeometry;
    }
  }
  stats.totalHpwlUm = hpwlSum;
  stats.averageNetLengthUm =
      withGeometry > 0 ? hpwlSum / static_cast<double>(withGeometry) : 0.0;

  {
    std::vector<NetSummary> byLength = summaries;
    const std::size_t take = std::min(options.topN, byLength.size());
    std::partial_sort(byLength.begin(), byLength.begin() + take, byLength.end(),
                      [](const NetSummary& a, const NetSummary& b) {
                        if (a.hpwlUm != b.hpwlUm) return a.hpwlUm > b.hpwlUm;
                        return a.name < b.name;
                      });
    byLength.resize(take);
    stats.longestNets = std::move(byLength);
  }

  // -- density grid ---------------------------------------------------------
  // Bin the placed cells into a uniform grid over the cells' own bounding box
  // and report the most crowded bins. This is a coarse stand-in for the
  // placement-density map a real tool draws, and it highlights where cells
  // cluster -- the regions most likely to be routing hot spots.
  const std::size_t divisions = std::max<std::size_t>(1, options.gridDivisions);
  stats.gridColumns = divisions;
  stats.gridRows = divisions;

  double minX = std::numeric_limits<double>::max();
  double maxX = std::numeric_limits<double>::lowest();
  double minY = std::numeric_limits<double>::max();
  double maxY = std::numeric_limits<double>::lowest();
  for (const Cell& cell : cells) {
    if (!cell.placed) continue;
    minX = std::min(minX, cell.x);
    maxX = std::max(maxX, cell.x);
    minY = std::min(minY, cell.y);
    maxY = std::max(maxY, cell.y);
  }
  if (stats.die.valid()) {
    minX = stats.die.minX;
    minY = stats.die.minY;
    maxX = stats.die.maxX;
    maxY = stats.die.maxY;
  }

  const double width = maxX - minX;
  const double height = maxY - minY;
  if (!(width > 0.0) || !(height > 0.0)) {
    return stats;
  }

  std::vector<DensityBin> bins(divisions * divisions);
  for (std::size_t row = 0; row < divisions; ++row) {
    for (std::size_t column = 0; column < divisions; ++column) {
      DensityBin& bin = bins[row * divisions + column];
      bin.column = column;
      bin.row = row;
      bin.minX = minX + (width * static_cast<double>(column)) / static_cast<double>(divisions);
      bin.maxX = minX + (width * static_cast<double>(column + 1)) / static_cast<double>(divisions);
      bin.minY = minY + (height * static_cast<double>(row)) / static_cast<double>(divisions);
      bin.maxY = minY + (height * static_cast<double>(row + 1)) / static_cast<double>(divisions);
    }
  }

  for (const Cell& cell : cells) {
    if (!cell.placed) continue;
    auto index = [divisions](double value, double origin, double extent) {
      const double fraction = (value - origin) / extent;
      const auto raw = static_cast<long long>(fraction * static_cast<double>(divisions));
      return static_cast<std::size_t>(
          std::min<long long>(std::max<long long>(raw, 0),
                              static_cast<long long>(divisions) - 1));
    };
    const std::size_t column = index(cell.x, minX, width);
    const std::size_t row = index(cell.y, minY, height);
    ++bins[row * divisions + column].cellCount;
  }

  stats.averageCellsPerBin =
      static_cast<double>(stats.placedCells) / static_cast<double>(bins.size());

  const std::size_t take = std::min(options.topN, bins.size());
  std::partial_sort(bins.begin(), bins.begin() + take, bins.end(),
                    [](const DensityBin& a, const DensityBin& b) {
                      if (a.cellCount != b.cellCount) return a.cellCount > b.cellCount;
                      if (a.row != b.row) return a.row < b.row;
                      return a.column < b.column;
                    });
  bins.resize(take);
  stats.densestBins = std::move(bins);

  return stats;
}

}  // namespace pdo
