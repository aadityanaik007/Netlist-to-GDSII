#include "pdo/Netlist.hpp"

#include <algorithm>

namespace pdo {

PinLibrary PinLibrary::nangate45() {
  PinLibrary library;
  // Output pin names in the Nangate45 / FreePDK45 open cell library.
  //   Z, ZN  - combinational outputs (buffers/inverters/gates)
  //   Q, QN  - flip-flop and latch outputs
  //   S, CO  - sum and carry-out of the full/half adders
  // Every other pin name in this library (A, A1..A4, B, B1, B2, CK, D, RN, SN,
  // CI, SE, SI) is an input.
  for (const char* name : {"Z", "ZN", "Q", "QN", "S", "CO"}) {
    library.outputPins_.insert(name);
  }
  return library;
}

PinDirection PinLibrary::direction(const std::string& cellType,
                                   const std::string& pinName) const {
  // Exception to the name rule: on a multiplexer, S is the *select input*, not
  // the adder-style sum output. Without this, every MUX would appear to have two
  // drivers on its select net.
  if (pinName == "S" && cellType.rfind("MUX", 0) == 0) {
    return PinDirection::Input;
  }
  if (outputPins_.count(pinName) > 0) {
    return PinDirection::Output;
  }
  return PinDirection::Input;
}

CellId Netlist::addCell(std::string name, std::string type) {
  const auto existing = cellIndex_.find(name);
  if (existing != cellIndex_.end()) {
    return existing->second;
  }
  const CellId id = cells_.size();
  cellIndex_.emplace(name, id);
  Cell cell;
  cell.name = std::move(name);
  cell.type = std::move(type);
  cells_.push_back(std::move(cell));
  cellNets_.emplace_back();
  return id;
}

NetId Netlist::findOrAddNet(const std::string& name) {
  const auto existing = netIndex_.find(name);
  if (existing != netIndex_.end()) {
    return existing->second;
  }
  const NetId id = nets_.size();
  netIndex_.emplace(name, id);
  Net net;
  net.name = name;
  nets_.push_back(std::move(net));
  return id;
}

void Netlist::connect(CellId cell, std::string pinName, NetId net,
                      PinDirection direction) {
  if (cell >= cells_.size() || net >= nets_.size()) {
    return;
  }
  if (direction == PinDirection::Unknown) {
    ++unknownDirectionPins_;
  }

  Pin pin;
  pin.name = std::move(pinName);
  pin.net = net;
  pin.direction = direction;

  if (direction == PinDirection::Output) {
    if (nets_[net].hasDriver() && nets_[net].driver != cell) {
      // Recorded rather than thrown: a real netlist should never do this, but a
      // parse or pin-direction mistake would, and the audit must be able to say so.
      multiDriven_.push_back(nets_[net].name);
    } else {
      nets_[net].driver = cell;
      nets_[net].driverPin = pin.name;
    }
  } else {
    nets_[net].sinks.push_back(cell);
  }

  cells_[cell].pins.push_back(std::move(pin));

  std::vector<NetId>& adjacency = cellNets_[cell];
  if (std::find(adjacency.begin(), adjacency.end(), net) == adjacency.end()) {
    adjacency.push_back(net);
  }
}

void Netlist::markPort(const std::string& netName) {
  const auto it = netIndex_.find(netName);
  if (it != netIndex_.end()) {
    nets_[it->second].connectsPort = true;
  }
}

std::optional<CellId> Netlist::findCell(const std::string& name) const {
  const auto it = cellIndex_.find(name);
  return it == cellIndex_.end() ? std::nullopt : std::optional<CellId>(it->second);
}

std::optional<NetId> Netlist::findNet(const std::string& name) const {
  const auto it = netIndex_.find(name);
  return it == netIndex_.end() ? std::nullopt : std::optional<NetId>(it->second);
}

const std::vector<NetId>& Netlist::netsOfCell(CellId cell) const {
  static const std::vector<NetId> kEmpty;
  return cell < cellNets_.size() ? cellNets_[cell] : kEmpty;
}

std::size_t Netlist::applyPlacement(
    const std::unordered_map<std::string, std::pair<double, double>>& positions) {
  std::size_t matched = 0;
  for (Cell& cell : cells_) {
    const auto it = positions.find(cell.name);
    if (it == positions.end()) {
      continue;
    }
    cell.x = it->second.first;
    cell.y = it->second.second;
    cell.placed = true;
    ++matched;
  }
  return matched;
}

std::size_t Netlist::placedCellCount() const {
  return static_cast<std::size_t>(
      std::count_if(cells_.begin(), cells_.end(),
                    [](const Cell& cell) { return cell.placed; }));
}

NetlistAudit Netlist::audit() const {
  NetlistAudit result;
  result.unknownDirectionPins = unknownDirectionPins_;
  result.multiDrivenNets = multiDriven_;

  for (const Net& net : nets_) {
    // A net driven by a top-level input port has no driving *cell*; that is
    // expected, not an error.
    if (!net.hasDriver() && !net.connectsPort) {
      result.undrivenNets.push_back(net.name);
    }
    if (net.sinks.empty() && !net.connectsPort) {
      result.danglingNets.push_back(net.name);
    }
  }
  return result;
}

}  // namespace pdo
