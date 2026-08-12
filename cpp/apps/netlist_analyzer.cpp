// netlist_analyzer -- connectivity and geometry analysis of a gate-level circuit.
//
// Reads the gate-level Verilog netlist OpenROAD produced and, optionally, the
// DEF that says where each cell was physically placed. Builds a driver->sinks
// graph and reports structure (cell/net counts, fanout distribution, the
// highest-fanout nets) plus geometry (per-net HPWL, the longest nets, and the
// most crowded regions of the die).
//
// OpenROAD did the placement. This program reads the result and analyses it.

#include <algorithm>
#include <exception>
#include <iostream>
#include <string>
#include <utility>
#include <vector>

#include "pdo/DefParser.hpp"
#include "pdo/Netlist.hpp"
#include "pdo/NetlistAnalysis.hpp"
#include "pdo/Table.hpp"
#include "pdo/VerilogParser.hpp"

namespace {

struct Options {
  std::string verilogPath;
  std::string defPath;
  std::size_t topN = 10;
  std::size_t grid = 8;
  bool showHelp = false;
};

void printUsage(const char* program) {
  std::cout << "Usage: " << program << " --netlist <file.v> [--def <file.def>] [options]\n\n"
            << "Analyse a gate-level netlist's connectivity, and its physical\n"
            << "geometry when a DEF is supplied.\n\n"
            << "Options:\n"
            << "  --netlist <path>  Gate-level Verilog, e.g. 6_final.v (required)\n"
            << "  --def <path>      DEF with placement, e.g. 6_final.def (optional)\n"
            << "  --top <n>         Entries per 'top N' table (default 10)\n"
            << "  --grid <n>        Density grid is n x n (default 8)\n"
            << "  -h, --help        This message.\n";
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
    const auto needCount = [&](std::size_t& target) {
      std::string value;
      if (!needValue(value)) return false;
      try {
        target = static_cast<std::size_t>(std::stoul(value));
      } catch (const std::exception&) {
        error = arg + " expects a positive integer, got '" + value + "'";
        return false;
      }
      return true;
    };

    if (arg == "-h" || arg == "--help") {
      options.showHelp = true;
      return true;
    }
    if (arg == "--netlist") {
      if (!needValue(options.verilogPath)) return false;
    } else if (arg == "--def") {
      if (!needValue(options.defPath)) return false;
    } else if (arg == "--top") {
      if (!needCount(options.topN)) return false;
    } else if (arg == "--grid") {
      if (!needCount(options.grid)) return false;
    } else {
      error = "unknown argument: " + arg;
      return false;
    }
  }
  if (options.verilogPath.empty()) {
    error = "--netlist is required";
    return false;
  }
  return true;
}

void printCellTypes(const pdo::NetlistStatistics& stats, std::size_t limit) {
  std::vector<std::pair<std::string, std::size_t>> types(stats.cellTypeHistogram.begin(),
                                                         stats.cellTypeHistogram.end());
  std::sort(types.begin(), types.end(),
            [](const auto& a, const auto& b) {
              if (a.second != b.second) return a.second > b.second;
              return a.first < b.first;
            });

  pdo::TextTable table;
  table.addColumn("cell type");
  table.addColumn("count", pdo::Align::Right);
  table.addColumn("share", pdo::Align::Right);
  const std::size_t shown = std::min(limit, types.size());
  for (std::size_t i = 0; i < shown; ++i) {
    const double share = stats.cellCount > 0
                             ? 100.0 * static_cast<double>(types[i].second) /
                                   static_cast<double>(stats.cellCount)
                             : 0.0;
    table.addRow({types[i].first, std::to_string(types[i].second),
                  pdo::formatNumber(share, 1) + "%"});
  }
  std::cout << table.render();
  if (types.size() > shown) {
    std::cout << "(" << types.size() - shown << " more cell type(s) not shown)\n";
  }
}

void printFanoutHistogram(const pdo::NetlistStatistics& stats) {
  pdo::TextTable table;
  table.addColumn("fanout", pdo::Align::Right);
  table.addColumn("nets", pdo::Align::Right);
  table.addColumn("share", pdo::Align::Right);
  table.addColumn("");

  for (const auto& entry : stats.fanoutHistogram) {
    const double share = stats.netCount > 0
                             ? 100.0 * static_cast<double>(entry.second) /
                                   static_cast<double>(stats.netCount)
                             : 0.0;
    // A short bar makes the shape of the distribution obvious at a glance.
    const auto barLength = static_cast<std::size_t>(share / 2.0);
    table.addRow({std::to_string(entry.first), std::to_string(entry.second),
                  pdo::formatNumber(share, 1) + "%", std::string(barLength, '#')});
  }
  std::cout << table.render();
}

void printNetTable(const std::vector<pdo::NetSummary>& nets, bool withGeometry,
                   const std::string& title) {
  std::cout << "\n" << title << "\n" << std::string(title.size(), '-') << "\n";
  pdo::TextTable table;
  table.addColumn("net");
  table.addColumn("fanout", pdo::Align::Right);
  if (withGeometry) {
    table.addColumn("HPWL(um)", pdo::Align::Right);
  }
  for (const pdo::NetSummary& net : nets) {
    std::vector<std::string> row{net.name, std::to_string(net.fanout)};
    if (withGeometry) {
      row.push_back(net.hasGeometry ? pdo::formatNumber(net.hpwlUm, 2) : "-");
    }
    table.addRow(std::move(row));
  }
  std::cout << table.render();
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
    const pdo::PinLibrary library = pdo::PinLibrary::nangate45();
    pdo::Netlist netlist;
    const pdo::VerilogParseStats parseStats =
        pdo::parseVerilogFile(options.verilogPath, library, netlist);

    pdo::DieArea die;
    std::size_t matched = 0;
    if (!options.defPath.empty()) {
      const pdo::DefPlacement placement = pdo::parseDefFile(options.defPath);
      die = placement.die;
      matched = netlist.applyPlacement(placement.positions);
      std::cout << "Loaded DEF: " << placement.componentCount() << " components, "
                << "die " << pdo::formatNumber(die.width(), 2) << " x "
                << pdo::formatNumber(die.height(), 2) << " um\n";
      std::cout << "Matched " << matched << " of " << netlist.cells().size()
                << " netlist instances to DEF coordinates\n";
    }

    pdo::AnalysisOptions analysisOptions;
    analysisOptions.topN = options.topN;
    analysisOptions.gridDivisions = options.grid;
    const pdo::NetlistStatistics stats = analyzeNetlist(netlist, analysisOptions, die);

    std::cout << "\nNetlist Connectivity Analysis\n"
              << "=============================\n"
              << "top module   : " << netlist.topModule() << "\n"
              << "netlist      : " << options.verilogPath << "\n"
              << "cells        : " << stats.cellCount << "\n"
              << "nets         : " << stats.netCount << "\n"
              << "pins         : " << stats.pinCount << "\n"
              << "port nets    : " << stats.portNetCount << "\n"
              << "cell types   : " << stats.cellTypeHistogram.size() << "\n"
              << "constant ties: " << parseStats.constantConnections << "\n";

    const pdo::NetlistAudit audit = netlist.audit();
    std::cout << "\nGraph audit\n-----------\n"
              << "unknown-direction pins : " << audit.unknownDirectionPins << "\n"
              << "multi-driven nets      : " << audit.multiDrivenNets.size() << "\n"
              << "undriven nets          : " << audit.undrivenNets.size() << "\n"
              << "dangling nets          : " << audit.danglingNets.size() << "\n";
    if (audit.clean()) {
      std::cout << "-> every net has exactly one driver; the pin-direction table is "
                   "consistent with this netlist.\n";
    } else {
      for (const std::string& name : audit.multiDrivenNets) {
        std::cout << "  ! multi-driven: " << name << "\n";
      }
      std::size_t shown = 0;
      for (const std::string& name : audit.undrivenNets) {
        if (shown++ >= 5) break;
        std::cout << "  ! undriven: " << name << "\n";
      }
    }

    std::cout << "\nCell type distribution\n----------------------\n";
    printCellTypes(stats, options.topN);

    std::cout << "\nFanout distribution\n-------------------\n"
              << "average " << pdo::formatNumber(stats.averageFanout, 2) << ", median "
              << stats.medianFanout << ", max " << stats.maxFanout << "\n";
    printFanoutHistogram(stats);

    printNetTable(stats.highestFanoutNets, stats.hasGeometry, "Highest-fanout nets");

    if (stats.hasGeometry) {
      std::cout << "\nGeometry\n--------\n"
                << "placed cells       : " << stats.placedCells << "\n"
                << "die area           : " << pdo::formatNumber(stats.die.area(), 1)
                << " um^2\n"
                << "total HPWL         : " << pdo::formatNumber(stats.totalHpwlUm, 1)
                << " um\n"
                << "average net length : " << pdo::formatNumber(stats.averageNetLengthUm, 2)
                << " um\n";

      printNetTable(stats.longestNets, true, "Longest nets (long-net candidates)");

      std::cout << "\nDensest regions (" << stats.gridColumns << "x" << stats.gridRows
                << " grid, average " << pdo::formatNumber(stats.averageCellsPerBin, 1)
                << " cells/bin)\n"
                << "--------------------------------------------------------\n";
      pdo::TextTable table;
      table.addColumn("col", pdo::Align::Right);
      table.addColumn("row", pdo::Align::Right);
      table.addColumn("cells", pdo::Align::Right);
      table.addColumn("vs avg", pdo::Align::Right);
      table.addColumn("region (um)");
      for (const pdo::DensityBin& bin : stats.densestBins) {
        const double ratio = stats.averageCellsPerBin > 0.0
                                 ? static_cast<double>(bin.cellCount) /
                                       stats.averageCellsPerBin
                                 : 0.0;
        table.addRow({std::to_string(bin.column), std::to_string(bin.row),
                      std::to_string(bin.cellCount),
                      pdo::formatNumber(ratio, 2) + "x",
                      "(" + pdo::formatNumber(bin.minX, 1) + "," +
                          pdo::formatNumber(bin.minY, 1) + ")-(" +
                          pdo::formatNumber(bin.maxX, 1) + "," +
                          pdo::formatNumber(bin.maxY, 1) + ")"});
      }
      std::cout << table.render();
    } else {
      std::cout << "\n(no DEF supplied -- pass --def to get net lengths and density)\n";
    }
    return 0;
  } catch (const std::exception& exception) {
    std::cerr << "error: " << exception.what() << "\n";
    return 1;
  }
}
