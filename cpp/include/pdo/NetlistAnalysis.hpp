// Connectivity and geometry statistics over a Netlist.

#ifndef PDO_NETLIST_ANALYSIS_HPP
#define PDO_NETLIST_ANALYSIS_HPP

#include <cstddef>
#include <map>
#include <string>
#include <vector>

#include "pdo/DefParser.hpp"
#include "pdo/Netlist.hpp"

namespace pdo {

/// A net summarised for reporting.
struct NetSummary {
  std::string name;
  std::size_t fanout = 0;
  double hpwlUm = 0.0;   ///< half-perimeter wirelength estimate, micrometres
  bool hasGeometry = false;
};

/// One bin of the placement-density grid.
struct DensityBin {
  std::size_t column = 0;
  std::size_t row = 0;
  std::size_t cellCount = 0;
  double minX = 0.0;
  double minY = 0.0;
  double maxX = 0.0;
  double maxY = 0.0;
};

/// Everything the analyzer computes about a circuit.
struct NetlistStatistics {
  // -- connectivity -------------------------------------------------------
  std::size_t cellCount = 0;
  std::size_t netCount = 0;
  std::size_t pinCount = 0;
  std::size_t portNetCount = 0;
  std::map<std::string, std::size_t> cellTypeHistogram;

  /// fanout value -> how many nets have exactly that fanout.
  std::map<std::size_t, std::size_t> fanoutHistogram;
  double averageFanout = 0.0;
  std::size_t maxFanout = 0;
  std::size_t medianFanout = 0;
  std::vector<NetSummary> highestFanoutNets;

  // -- geometry (only when a DEF was supplied) ----------------------------
  bool hasGeometry = false;
  std::size_t placedCells = 0;
  DieArea die;
  double totalHpwlUm = 0.0;
  double averageNetLengthUm = 0.0;
  std::vector<NetSummary> longestNets;

  /// Bins whose cell count is highest, i.e. the most crowded regions.
  std::vector<DensityBin> densestBins;
  std::size_t gridColumns = 0;
  std::size_t gridRows = 0;
  double averageCellsPerBin = 0.0;
};

/// Knobs for the analysis.
struct AnalysisOptions {
  std::size_t topN = 10;        ///< how many nets to list in each "top" table
  std::size_t gridDivisions = 8;  ///< density grid is gridDivisions x gridDivisions
};

/// Half-perimeter wirelength of one net: the perimeter of the smallest
/// axis-aligned box containing the driver and every sink, divided by two.
///
/// HPWL is the standard cheap estimate of how much wire a net needs. It is what
/// placers optimise, because computing real routed length for every candidate
/// placement would be far too slow. Returns 0 for nets with fewer than two
/// placed endpoints.
double computeHpwl(const Netlist& netlist, const Net& net);

/// Compute all statistics. Geometry sections are filled only if cells are placed.
///
/// `die` comes from the DEF and, when valid, anchors the density grid to the
/// real chip outline rather than to the cells' own bounding box -- otherwise an
/// empty chip corner would never show up as low density.
NetlistStatistics analyzeNetlist(const Netlist& netlist, const AnalysisOptions& options,
                                 const DieArea& die = DieArea{});

}  // namespace pdo

#endif  // PDO_NETLIST_ANALYSIS_HPP
