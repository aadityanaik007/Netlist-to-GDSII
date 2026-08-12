// An in-memory model of a gate-level circuit.
//
// The circuit is a bipartite graph: cells (logic gates and flip-flops) on one
// side, nets (wires) on the other, with a pin as each edge. Every net has one
// driver (the output pin sourcing it) and any number of sinks (input pins
// listening to it), which makes it a directed graph from driver to sinks.
//
// Storage: cells and nets live in contiguous std::vectors and refer to each
// other by integer index rather than by pointer or by name. That keeps the
// structure cache-friendly, makes it trivially copyable, and avoids the
// dangling-reference hazards of a pointer graph. Name lookup happens once at
// parse time via unordered_map; everything after that is O(1) index access.

#ifndef PDO_NETLIST_HPP
#define PDO_NETLIST_HPP

#include <cstddef>
#include <limits>
#include <optional>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace pdo {

using CellId = std::size_t;
using NetId = std::size_t;

inline constexpr std::size_t kInvalidId = std::numeric_limits<std::size_t>::max();

enum class PinDirection { Input, Output, Unknown };

/// A connection between one cell and one net.
struct Pin {
  std::string name;                              ///< library pin name, e.g. "A1", "ZN"
  NetId net = kInvalidId;
  PinDirection direction = PinDirection::Unknown;
};

/// One instance of a library cell.
struct Cell {
  std::string name;   ///< instance name, unique in the design
  std::string type;   ///< library cell type, e.g. "NAND2_X1"
  std::vector<Pin> pins;

  /// Placement, filled in from the DEF when available. Micrometres.
  bool placed = false;
  double x = 0.0;
  double y = 0.0;
};

/// One wire connecting a driver to one or more sinks.
struct Net {
  std::string name;
  CellId driver = kInvalidId;   ///< cell whose output pin sources this net
  std::string driverPin;
  std::vector<CellId> sinks;    ///< adjacency list of driven cells
  bool connectsPort = false;    ///< touches a top-level module port

  /// Number of loads on this net. High fanout means one gate drives many
  /// others, which slows the signal down and often needs buffering.
  std::size_t fanout() const noexcept { return sinks.size(); }
  bool hasDriver() const noexcept { return driver != kInvalidId; }
};

/// Decides whether a library pin is an input or an output.
///
/// Pin direction is a property of the *cell library* (the LEF/Liberty files),
/// not of the netlist -- a structural Verilog netlist just lists connections.
/// Rather than pull in a Liberty parser, this uses the Nangate45 naming
/// convention, which is a small closed set, and then verifies the result: a
/// correct table yields exactly one driver per net, and Netlist::audit()
/// reports any net where that does not hold.
class PinLibrary {
public:
  /// Table for the Nangate45 / FreePDK45 open cell library.
  static PinLibrary nangate45();

  PinDirection direction(const std::string& cellType, const std::string& pinName) const;

  void addOutputPin(std::string name) { outputPins_.insert(std::move(name)); }

private:
  std::unordered_set<std::string> outputPins_;
};

/// Result of checking the graph for structural problems.
struct NetlistAudit {
  std::vector<std::string> undrivenNets;      ///< no output pin drives them
  std::vector<std::string> multiDrivenNets;   ///< more than one driver (illegal)
  std::vector<std::string> danglingNets;      ///< driven but nothing listens
  std::size_t unknownDirectionPins = 0;       ///< pins the PinLibrary could not classify

  bool clean() const noexcept {
    return undrivenNets.empty() && multiDrivenNets.empty() && unknownDirectionPins == 0;
  }
};

/// The circuit graph.
class Netlist {
public:
  const std::string& topModule() const noexcept { return topModule_; }
  void setTopModule(std::string name) { topModule_ = std::move(name); }

  CellId addCell(std::string name, std::string type);
  NetId findOrAddNet(const std::string& name);

  /// Attach a cell pin to a net, recording the direction and updating adjacency.
  void connect(CellId cell, std::string pinName, NetId net, PinDirection direction);

  /// Mark a net as touching a top-level port (a primary input or output).
  void markPort(const std::string& netName);

  const std::vector<Cell>& cells() const noexcept { return cells_; }
  const std::vector<Net>& nets() const noexcept { return nets_; }

  std::optional<CellId> findCell(const std::string& name) const;
  std::optional<NetId> findNet(const std::string& name) const;

  /// Nets touching a given cell -- the cell-side adjacency list.
  const std::vector<NetId>& netsOfCell(CellId cell) const;

  /// Attach placement coordinates parsed from a DEF. Returns how many cells matched.
  std::size_t applyPlacement(
      const std::unordered_map<std::string, std::pair<double, double>>& positions);

  std::size_t placedCellCount() const;

  /// Check one-driver-per-net and related invariants.
  NetlistAudit audit() const;

private:
  std::string topModule_;
  std::vector<Cell> cells_;
  std::vector<Net> nets_;
  std::vector<std::vector<NetId>> cellNets_;
  std::unordered_map<std::string, CellId> cellIndex_;
  std::unordered_map<std::string, NetId> netIndex_;
  std::size_t unknownDirectionPins_ = 0;
  std::vector<std::string> multiDriven_;
};

}  // namespace pdo

#endif  // PDO_NETLIST_HPP
