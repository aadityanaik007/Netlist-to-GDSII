#include "pdo/VerilogParser.hpp"

#include <cctype>
#include <fstream>
#include <sstream>
#include <unordered_set>
#include <vector>

namespace pdo {
namespace {

/// Verilog keywords that introduce a declaration rather than an instance.
const std::unordered_set<std::string>& declarationKeywords() {
  static const std::unordered_set<std::string> keywords = {
      "input", "output", "inout", "wire", "reg", "tri", "supply0", "supply1",
      "parameter", "localparam", "assign", "defparam", "specify", "endspecify"};
  return keywords;
}

struct Token {
  enum class Kind { Identifier, Number, Symbol, End };
  Kind kind = Kind::End;
  std::string text;
  std::size_t line = 0;
};

/// Tokeniser for the structural Verilog subset.
class Lexer {
public:
  explicit Lexer(const std::string& text) : text_(text) {}

  Token next() {
    skipTrivia();
    if (pos_ >= text_.size()) {
      return {Token::Kind::End, "", line_};
    }

    const std::size_t startLine = line_;
    const char c = text_[pos_];

    // Escaped identifier: backslash, then everything up to whitespace.
    if (c == '\\') {
      ++pos_;
      const std::size_t start = pos_;
      while (pos_ < text_.size() && !std::isspace(static_cast<unsigned char>(text_[pos_]))) {
        ++pos_;
      }
      return {Token::Kind::Identifier, text_.substr(start, pos_ - start), startLine};
    }

    if (std::isalpha(static_cast<unsigned char>(c)) || c == '_') {
      const std::size_t start = pos_;
      while (pos_ < text_.size()) {
        const char d = text_[pos_];
        if (std::isalnum(static_cast<unsigned char>(d)) || d == '_' || d == '$') {
          ++pos_;
        } else {
          break;
        }
      }
      return {Token::Kind::Identifier, text_.substr(start, pos_ - start), startLine};
    }

    if (std::isdigit(static_cast<unsigned char>(c))) {
      const std::size_t start = pos_;
      // Covers plain integers and sized literals such as 1'b0 / 8'hFF.
      while (pos_ < text_.size()) {
        const char d = text_[pos_];
        if (std::isalnum(static_cast<unsigned char>(d)) || d == '\'' || d == '_') {
          ++pos_;
        } else {
          break;
        }
      }
      return {Token::Kind::Number, text_.substr(start, pos_ - start), startLine};
    }

    ++pos_;
    return {Token::Kind::Symbol, std::string(1, c), startLine};
  }

private:
  void skipTrivia() {
    while (pos_ < text_.size()) {
      const char c = text_[pos_];
      if (c == '\n') {
        ++line_;
        ++pos_;
      } else if (std::isspace(static_cast<unsigned char>(c))) {
        ++pos_;
      } else if (c == '/' && pos_ + 1 < text_.size() && text_[pos_ + 1] == '/') {
        while (pos_ < text_.size() && text_[pos_] != '\n') {
          ++pos_;
        }
      } else if (c == '/' && pos_ + 1 < text_.size() && text_[pos_ + 1] == '*') {
        pos_ += 2;
        while (pos_ + 1 < text_.size() && !(text_[pos_] == '*' && text_[pos_ + 1] == '/')) {
          if (text_[pos_] == '\n') ++line_;
          ++pos_;
        }
        pos_ = std::min(pos_ + 2, text_.size());
      } else if (c == '`') {
        // Compiler directive (`timescale, `celldefine): skip the line.
        while (pos_ < text_.size() && text_[pos_] != '\n') {
          ++pos_;
        }
      } else {
        return;
      }
    }
  }

  const std::string& text_;
  std::size_t pos_ = 0;
  std::size_t line_ = 1;
};

/// Token stream with one-token lookahead.
class TokenStream {
public:
  explicit TokenStream(const std::string& text) : lexer_(text) { advance(); }

  const Token& peek() const { return current_; }

  Token take() {
    Token token = current_;
    advance();
    return token;
  }

  bool atEnd() const { return current_.kind == Token::Kind::End; }

  bool isSymbol(char c) const {
    return current_.kind == Token::Kind::Symbol && current_.text.size() == 1 &&
           current_.text[0] == c;
  }

  bool consumeSymbol(char c) {
    if (isSymbol(c)) {
      advance();
      return true;
    }
    return false;
  }

  /// Skip everything up to and including the next top-level ';'.
  void skipToSemicolon() {
    int depth = 0;
    while (!atEnd()) {
      if (isSymbol('(')) ++depth;
      if (isSymbol(')')) --depth;
      if (depth <= 0 && isSymbol(';')) {
        advance();
        return;
      }
      advance();
    }
  }

private:
  void advance() { current_ = lexer_.next(); }

  Lexer lexer_;
  Token current_;
};

/// Read a net reference: an identifier optionally followed by a [bit] or
/// [msb:lsb] selector, which becomes part of the net's name.
std::string parseNetReference(TokenStream& stream) {
  if (stream.peek().kind == Token::Kind::Number) {
    return stream.take().text;  // constant such as 1'b0
  }
  if (stream.peek().kind != Token::Kind::Identifier) {
    return {};
  }
  std::string name = stream.take().text;
  if (stream.isSymbol('[')) {
    std::string suffix = "[";
    stream.take();
    while (!stream.atEnd() && !stream.isSymbol(']')) {
      suffix += stream.take().text;
    }
    stream.consumeSymbol(']');
    suffix += "]";
    name += suffix;
  }
  return name;
}

bool isConstant(const std::string& text) {
  return text.find('\'') != std::string::npos;
}

std::string baseName(const std::string& name) {
  const std::size_t bracket = name.find('[');
  return bracket == std::string::npos ? name : name.substr(0, bracket);
}

}  // namespace

std::string normalizeName(const std::string& name) {
  std::string out;
  out.reserve(name.size());
  for (const char c : name) {
    if (c != '\\') {
      out.push_back(c);
    }
  }
  return out;
}

VerilogParseStats parseVerilog(const std::string& text, const PinLibrary& library,
                               Netlist& netlist) {
  TokenStream stream(text);
  VerilogParseStats stats;
  std::unordered_set<std::string> portNames;
  bool inModule = false;

  while (!stream.atEnd()) {
    const Token token = stream.peek();

    if (token.kind != Token::Kind::Identifier) {
      stream.take();
      continue;
    }

    if (token.text == "module") {
      stream.take();
      if (stream.peek().kind != Token::Kind::Identifier) {
        throw VerilogParseError("expected a module name after 'module'", token.line);
      }
      netlist.setTopModule(normalizeName(stream.take().text));
      inModule = true;
      // Port list in the header: record the names, ignore the punctuation.
      if (stream.consumeSymbol('(')) {
        int depth = 1;
        while (!stream.atEnd() && depth > 0) {
          if (stream.isSymbol('(')) ++depth;
          if (stream.isSymbol(')')) {
            --depth;
            stream.take();
            continue;
          }
          const Token inner = stream.take();
          if (inner.kind == Token::Kind::Identifier) {
            portNames.insert(normalizeName(inner.text));
          }
        }
      }
      stream.consumeSymbol(';');
      continue;
    }

    if (token.text == "endmodule") {
      stream.take();
      inModule = false;
      continue;
    }

    if (!inModule) {
      stream.take();
      continue;
    }

    if (declarationKeywords().count(token.text) > 0) {
      const bool isPortDecl =
          token.text == "input" || token.text == "output" || token.text == "inout";
      const bool isWireDecl = token.text == "wire" || token.text == "reg";
      stream.take();

      // Optional [msb:lsb] range.
      if (stream.isSymbol('[')) {
        while (!stream.atEnd() && !stream.isSymbol(']')) {
          stream.take();
        }
        stream.consumeSymbol(']');
      }

      while (!stream.atEnd() && !stream.isSymbol(';')) {
        if (stream.peek().kind == Token::Kind::Identifier) {
          const std::string name = normalizeName(parseNetReference(stream));
          if (isPortDecl) {
            portNames.insert(baseName(name));
            ++stats.ports;
          } else if (isWireDecl) {
            ++stats.declaredWires;
          }
        } else {
          stream.take();
        }
      }
      stream.consumeSymbol(';');
      continue;
    }

    // Otherwise: an instantiation, `TYPE instance ( .pin(net), ... );`
    const std::string cellType = normalizeName(stream.take().text);
    if (stream.peek().kind != Token::Kind::Identifier) {
      // Not an instantiation after all (e.g. an unsupported construct).
      stream.skipToSemicolon();
      continue;
    }
    const std::string instanceName = normalizeName(stream.take().text);

    if (!stream.consumeSymbol('(')) {
      stream.skipToSemicolon();
      continue;
    }

    const CellId cell = netlist.addCell(instanceName, cellType);
    ++stats.instances;

    while (!stream.atEnd() && !stream.isSymbol(')')) {
      if (!stream.consumeSymbol('.')) {
        stream.take();  // positional connections are not emitted by synthesis
        continue;
      }
      if (stream.peek().kind != Token::Kind::Identifier) {
        continue;
      }
      const std::string pinName = stream.take().text;
      if (!stream.consumeSymbol('(')) {
        continue;
      }
      const std::string netName = normalizeName(parseNetReference(stream));
      stream.consumeSymbol(')');
      stream.consumeSymbol(',');

      if (netName.empty()) {
        continue;  // unconnected pin: `.A()`
      }
      if (isConstant(netName)) {
        ++stats.constantConnections;
        continue;  // tied to a constant, not a real net
      }

      const NetId net = netlist.findOrAddNet(netName);
      netlist.connect(cell, pinName, net, library.direction(cellType, pinName));
      ++stats.connections;
    }
    stream.consumeSymbol(')');
    stream.consumeSymbol(';');
  }

  // A net whose base name is a module port is driven (or read) from outside the
  // module, so it must not be reported as undriven or dangling.
  for (const Net& net : netlist.nets()) {
    if (portNames.count(baseName(net.name)) > 0) {
      netlist.markPort(net.name);
    }
  }
  return stats;
}

VerilogParseStats parseVerilogFile(const std::string& path, const PinLibrary& library,
                                   Netlist& netlist) {
  std::ifstream stream(path, std::ios::binary);
  if (!stream) {
    throw VerilogParseError("cannot open Verilog file: " + path, 0);
  }
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  return parseVerilog(buffer.str(), library, netlist);
}

}  // namespace pdo
