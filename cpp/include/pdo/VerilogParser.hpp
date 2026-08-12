// A parser for structural (gate-level) Verilog.
//
// This handles the subset a synthesis tool emits -- module header, port and wire
// declarations, and cell instantiations with named port connections:
//
//     module gcd (clk, req_val, resp_msg);
//       input clk;
//       wire _000_;
//       NAND2_X1 _498_ (.A1(_051_), .A2(_052_), .ZN(_000_));
//     endmodule
//
// It deliberately does NOT handle behavioural Verilog (always blocks,
// expressions, generate). A post-synthesis netlist contains none of that, and
// supporting it would turn a readable ~300-line parser into a language
// front-end.

#ifndef PDO_VERILOG_PARSER_HPP
#define PDO_VERILOG_PARSER_HPP

#include <stdexcept>
#include <string>

#include "pdo/Netlist.hpp"

namespace pdo {

class VerilogParseError : public std::runtime_error {
public:
  VerilogParseError(const std::string& message, std::size_t line)
      : std::runtime_error("line " + std::to_string(line) + ": " + message), line_(line) {}

  std::size_t line() const noexcept { return line_; }

private:
  std::size_t line_;
};

/// Statistics about what the parser saw, useful for sanity-checking a parse.
struct VerilogParseStats {
  std::size_t instances = 0;
  std::size_t connections = 0;
  std::size_t constantConnections = 0;  ///< pins tied to 1'b0 / 1'b1
  std::size_t ports = 0;
  std::size_t declaredWires = 0;
};

/// Parse structural Verilog text into a Netlist.
///
/// `library` decides which pins are outputs; see PinLibrary.
VerilogParseStats parseVerilog(const std::string& text, const PinLibrary& library,
                               Netlist& netlist);

/// Read and parse a Verilog file.
VerilogParseStats parseVerilogFile(const std::string& path, const PinLibrary& library,
                                   Netlist& netlist);

/// Strip Verilog/DEF escaping so the same object has the same name in both.
///
/// Verilog writes an escaped identifier as `\dpath.a$b[0] ` (leading backslash,
/// terminated by whitespace); DEF writes the same name as `dpath.a$b\[0\]`
/// (backslash before each special character). Removing every backslash maps both
/// spellings onto the same key, which is what lets DEF coordinates be joined
/// onto Verilog instances.
std::string normalizeName(const std::string& name);

}  // namespace pdo

#endif  // PDO_VERILOG_PARSER_HPP
