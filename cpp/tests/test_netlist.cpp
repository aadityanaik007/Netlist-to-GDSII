// Tests for Verilog parsing, the circuit graph, DEF parsing and geometry.

#include <string>

#include "TestFramework.hpp"
#include "pdo/DefParser.hpp"
#include "pdo/Netlist.hpp"
#include "pdo/NetlistAnalysis.hpp"
#include "pdo/VerilogParser.hpp"

using pdo::AnalysisOptions;
using pdo::DefParseError;
using pdo::Netlist;
using pdo::PinDirection;
using pdo::PinLibrary;
using pdo::VerilogParseError;

namespace {

// A tiny but structurally realistic netlist:
//   in -> INV(u1) -> n1 -> {NAND(u2).A1, NAND(u3).A1}   (n1 has fanout 2)
constexpr const char* kNetlist = R"(
module tiny (in, clk, out);
  input in;
  input clk;
  output out;
  wire n1;
  wire n2;
  wire n3;

  INV_X1   u1 (.A(in), .ZN(n1));
  NAND2_X1 u2 (.A1(n1), .A2(in), .ZN(n2));
  NAND2_X1 u3 (.A1(n1), .A2(n2), .ZN(n3));
  DFF_X1   u4 (.D(n3), .CK(clk), .Q(out));
endmodule
)";

Netlist parse(const char* text) {
  Netlist netlist;
  pdo::parseVerilog(text, PinLibrary::nangate45(), netlist);
  return netlist;
}

}  // namespace

// --- pin directions --------------------------------------------------------

TEST_CASE("nangate45 pin directions classify outputs correctly") {
  const PinLibrary library = PinLibrary::nangate45();
  CHECK(library.direction("INV_X1", "ZN") == PinDirection::Output);
  CHECK(library.direction("BUF_X1", "Z") == PinDirection::Output);
  CHECK(library.direction("DFF_X1", "Q") == PinDirection::Output);
  CHECK(library.direction("DFF_X1", "QN") == PinDirection::Output);
  CHECK(library.direction("INV_X1", "A") == PinDirection::Input);
  CHECK(library.direction("NAND2_X1", "A1") == PinDirection::Input);
  CHECK(library.direction("DFF_X1", "CK") == PinDirection::Input);
  CHECK(library.direction("DFF_X1", "D") == PinDirection::Input);
}

TEST_CASE("S is an adder output but a multiplexer input") {
  const PinLibrary library = PinLibrary::nangate45();
  CHECK(library.direction("FA_X1", "S") == PinDirection::Output);
  // Without this exception every MUX select net would look double-driven.
  CHECK(library.direction("MUX2_X1", "S") == PinDirection::Input);
  CHECK(library.direction("MUX2_X1", "Z") == PinDirection::Output);
}

// --- Verilog parsing -------------------------------------------------------

TEST_CASE("parses instances, types and the module name") {
  const Netlist netlist = parse(kNetlist);
  CHECK_EQ(netlist.topModule(), std::string("tiny"));
  CHECK_EQ(netlist.cells().size(), std::size_t(4));
  CHECK(netlist.findCell("u1").has_value());
  CHECK(netlist.findCell("u4").has_value());
  CHECK(!netlist.findCell("nonexistent").has_value());
  CHECK_EQ(netlist.cells()[*netlist.findCell("u2")].type, std::string("NAND2_X1"));
}

TEST_CASE("builds driver and sink relationships") {
  const Netlist netlist = parse(kNetlist);
  const auto n1 = netlist.findNet("n1");
  CHECK(n1.has_value());
  const pdo::Net& net = netlist.nets()[*n1];
  CHECK(net.hasDriver());
  CHECK_EQ(netlist.cells()[net.driver].name, std::string("u1"));
  CHECK_EQ(net.driverPin, std::string("ZN"));
  CHECK_EQ(net.fanout(), std::size_t(2));  // drives u2.A1 and u3.A1
}

TEST_CASE("every net has exactly one driver") {
  const pdo::NetlistAudit audit = parse(kNetlist).audit();
  CHECK_EQ(audit.multiDrivenNets.size(), std::size_t(0));
  CHECK_EQ(audit.undrivenNets.size(), std::size_t(0));
  CHECK_EQ(audit.unknownDirectionPins, std::size_t(0));
  CHECK(audit.clean());
}

TEST_CASE("adjacency lists connect cells to their nets") {
  const Netlist netlist = parse(kNetlist);
  // u2 touches n1, in, n2.
  CHECK_EQ(netlist.netsOfCell(*netlist.findCell("u2")).size(), std::size_t(3));
}

TEST_CASE("strips comments and directives") {
  const Netlist netlist = parse(R"(
    `timescale 1ns/1ps
    // leading comment
    module m (a);
      input a;      /* block
                       comment */
      wire w;
      INV_X1 g (.A(a), .ZN(w));  // trailing
    endmodule
  )");
  CHECK_EQ(netlist.cells().size(), std::size_t(1));
  CHECK_EQ(netlist.topModule(), std::string("m"));
}

TEST_CASE("handles escaped identifiers and bus bits") {
  const Netlist netlist = parse(R"(
    module m (a);
      input [3:0] a;
      wire \weird.name$here[2] ;
      INV_X1 \inst$0 (.A(a[3]), .ZN(\weird.name$here[2] ));
    endmodule
  )");
  CHECK(netlist.findCell("inst$0").has_value());
  CHECK(netlist.findNet("weird.name$here[2]").has_value());
  CHECK(netlist.findNet("a[3]").has_value());
}

TEST_CASE("bus port bits are recognised as ports, not undriven nets") {
  const pdo::NetlistAudit audit = parse(R"(
    module m (a, y);
      input [3:0] a;
      output y;
      INV_X1 g (.A(a[2]), .ZN(y));
    endmodule
  )").audit();
  CHECK_EQ(audit.undrivenNets.size(), std::size_t(0));
}

TEST_CASE("constant ties are not turned into nets") {
  Netlist netlist;
  const auto stats = pdo::parseVerilog(R"(
    module m (y);
      output y;
      INV_X1 g (.A(1'b0), .ZN(y));
    endmodule
  )", PinLibrary::nangate45(), netlist);
  CHECK_EQ(stats.constantConnections, std::size_t(1));
  CHECK(!netlist.findNet("1'b0").has_value());
}

TEST_CASE("detects a genuinely multi-driven net") {
  const pdo::NetlistAudit audit = parse(R"(
    module m (a, b);
      input a;
      input b;
      wire shorted;
      INV_X1 g1 (.A(a), .ZN(shorted));
      INV_X1 g2 (.A(b), .ZN(shorted));
    endmodule
  )").audit();
  CHECK_EQ(audit.multiDrivenNets.size(), std::size_t(1));
  CHECK(!audit.clean());
}

TEST_CASE("unconnected pins are skipped") {
  const Netlist netlist = parse(R"(
    module m (a, y);
      input a; output y;
      DFF_X1 g (.D(a), .CK(a), .Q(y), .QN());
    endmodule
  )");
  CHECK_EQ(netlist.cells().size(), std::size_t(1));
  CHECK(!netlist.findNet("").has_value());
}

TEST_CASE("empty and non-module input parses to an empty netlist") {
  CHECK_EQ(parse("").cells().size(), std::size_t(0));
  CHECK_EQ(parse("// only a comment\n").cells().size(), std::size_t(0));
}

TEST_CASE("a module without a name is rejected") {
  Netlist netlist;
  CHECK_THROWS_AS(pdo::parseVerilog("module ;", PinLibrary::nangate45(), netlist),
                  VerilogParseError);
}

TEST_CASE("normalizeName reconciles Verilog and DEF escaping") {
  // Verilog: "\dpath.a$b[0] "  DEF: "dpath.a$b\[0\]"  -> same key.
  CHECK_EQ(pdo::normalizeName("dpath.a$b[0]"), std::string("dpath.a$b[0]"));
  CHECK_EQ(pdo::normalizeName("dpath.a$b\\[0\\]"), std::string("dpath.a$b[0]"));
}

// --- DEF parsing -----------------------------------------------------------

namespace {
constexpr const char* kDef = R"(VERSION 5.8 ;
DESIGN tiny ;
UNITS DISTANCE MICRONS 2000 ;
DIEAREA ( 0 0 ) ( 20000 10000 ) ;
COMPONENTS 3 ;
    - u1 INV_X1 + PLACED ( 2000 4000 ) N ;
    - u2 NAND2_X1 + SOURCE DIST + PLACED ( 6000 4000 ) FS ;
    - u3 NAND2_X1 + FIXED ( 10000 8000 ) N ;
END COMPONENTS
END DESIGN
)";
}

TEST_CASE("parses DEF units, die area and placement") {
  const pdo::DefPlacement placement = pdo::parseDef(kDef);
  CHECK_EQ(placement.designName, std::string("tiny"));
  CHECK_NEAR(placement.unitsPerMicron, 2000.0, 1e-9);
  // Coordinates are converted from DEF units to micrometres.
  CHECK_NEAR(placement.die.width(), 10.0, 1e-9);
  CHECK_NEAR(placement.die.height(), 5.0, 1e-9);
  CHECK_EQ(placement.componentCount(), std::size_t(3));
  CHECK_NEAR(placement.positions.at("u1").first, 1.0, 1e-9);
  CHECK_NEAR(placement.positions.at("u1").second, 2.0, 1e-9);
  CHECK_NEAR(placement.positions.at("u2").first, 3.0, 1e-9);
}

TEST_CASE("FIXED components carry coordinates too") {
  const pdo::DefPlacement placement = pdo::parseDef(kDef);
  CHECK_NEAR(placement.positions.at("u3").first, 5.0, 1e-9);
  CHECK_NEAR(placement.positions.at("u3").second, 4.0, 1e-9);
}

TEST_CASE("missing DEF file reports an error") {
  CHECK_THROWS_AS(pdo::parseDefFile("does/not/exist.def"), DefParseError);
}

// --- geometry --------------------------------------------------------------

TEST_CASE("HPWL is the half-perimeter of the net bounding box") {
  Netlist netlist = parse(kNetlist);
  const pdo::DefPlacement placement = pdo::parseDef(kDef);
  const std::size_t matched = netlist.applyPlacement(placement.positions);
  CHECK_EQ(matched, std::size_t(3));  // u4 is absent from this DEF
  CHECK_EQ(netlist.placedCellCount(), std::size_t(3));

  // n1: driver u1 (1,2), sinks u2 (3,2) and u3 (5,4).
  // bbox x:[1,5] y:[2,4] -> half perimeter = 4 + 2 = 6
  const pdo::Net& n1 = netlist.nets()[*netlist.findNet("n1")];
  CHECK_NEAR(pdo::computeHpwl(netlist, n1), 6.0, 1e-9);
}

TEST_CASE("a net with fewer than two placed endpoints has zero length") {
  Netlist netlist = parse(kNetlist);
  std::unordered_map<std::string, std::pair<double, double>> single;
  single["u1"] = {1.0, 1.0};
  netlist.applyPlacement(single);
  const pdo::Net& n1 = netlist.nets()[*netlist.findNet("n1")];
  CHECK_NEAR(pdo::computeHpwl(netlist, n1), 0.0, 1e-12);
}

TEST_CASE("analysis reports counts, fanout and geometry") {
  Netlist netlist = parse(kNetlist);
  const pdo::DefPlacement placement = pdo::parseDef(kDef);
  netlist.applyPlacement(placement.positions);

  AnalysisOptions options;
  options.topN = 3;
  options.gridDivisions = 2;
  const pdo::NetlistStatistics stats = analyzeNetlist(netlist, options, placement.die);

  CHECK_EQ(stats.cellCount, std::size_t(4));
  CHECK_EQ(stats.maxFanout, std::size_t(2));       // n1 and `in` both drive two loads
  CHECK_EQ(stats.cellTypeHistogram.at("NAND2_X1"), std::size_t(2));
  CHECK(stats.hasGeometry);
  CHECK_EQ(stats.placedCells, std::size_t(3));
  CHECK(stats.totalHpwlUm > 0.0);
  CHECK_EQ(stats.highestFanoutNets.size(), std::size_t(3));
  // Sorted descending by fanout.
  CHECK(stats.highestFanoutNets[0].fanout >= stats.highestFanoutNets[1].fanout);
  CHECK_EQ(stats.gridColumns, std::size_t(2));
  CHECK(!stats.densestBins.empty());
}

TEST_CASE("analysis without placement omits geometry but still reports connectivity") {
  const Netlist netlist = parse(kNetlist);
  const pdo::NetlistStatistics stats = analyzeNetlist(netlist, AnalysisOptions{});
  CHECK(!stats.hasGeometry);
  CHECK_EQ(stats.cellCount, std::size_t(4));
  CHECK(stats.maxFanout > 0);
  CHECK_EQ(stats.longestNets.size(), std::size_t(0));
  CHECK_NEAR(stats.totalHpwlUm, 0.0, 1e-12);
}

TEST_CASE("fanout histogram totals the net count") {
  const pdo::NetlistStatistics stats =
      analyzeNetlist(parse(kNetlist), AnalysisOptions{});
  std::size_t total = 0;
  for (const auto& entry : stats.fanoutHistogram) {
    total += entry.second;
  }
  CHECK_EQ(total, stats.netCount);
}

TEST_CASE("analysing an empty netlist does not crash or divide by zero") {
  const Netlist empty;
  const pdo::NetlistStatistics stats = analyzeNetlist(empty, AnalysisOptions{});
  CHECK_EQ(stats.cellCount, std::size_t(0));
  CHECK_EQ(stats.netCount, std::size_t(0));
  CHECK_NEAR(stats.averageFanout, 0.0, 1e-12);
}

PDO_TEST_MAIN("netlist")
