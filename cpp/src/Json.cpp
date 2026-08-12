#include "pdo/Json.hpp"

#include <cctype>
#include <cstdio>
#include <fstream>
#include <sstream>

namespace pdo {
namespace {

/// Recursive-descent JSON parser over a borrowed string.
///
/// The parser never copies the input; it walks a single cursor and builds nodes
/// bottom-up. Depth is capped so a hostile or corrupt file cannot exhaust the
/// call stack.
class Parser {
public:
  explicit Parser(const std::string& text) : text_(text) {}

  JsonValue parse() {
    skipWhitespace();
    JsonValue value = parseValue(0);
    skipWhitespace();
    if (pos_ != text_.size()) {
      fail("trailing content after JSON document");
    }
    return value;
  }

private:
  static constexpr int kMaxDepth = 200;

  [[noreturn]] void fail(const std::string& message) const {
    throw JsonParseError(message, pos_);
  }

  bool atEnd() const noexcept { return pos_ >= text_.size(); }
  char peek() const { return atEnd() ? '\0' : text_[pos_]; }

  void skipWhitespace() {
    while (!atEnd()) {
      const char c = text_[pos_];
      if (c == ' ' || c == '\t' || c == '\n' || c == '\r') {
        ++pos_;
      } else {
        break;
      }
    }
  }

  void expect(char c) {
    if (atEnd() || text_[pos_] != c) {
      fail(std::string("expected '") + c + "'");
    }
    ++pos_;
  }

  bool consumeLiteral(const char* literal) {
    const std::size_t length = std::char_traits<char>::length(literal);
    if (text_.compare(pos_, length, literal) == 0) {
      pos_ += length;
      return true;
    }
    return false;
  }

  JsonValue parseValue(int depth) {
    if (depth > kMaxDepth) {
      fail("maximum nesting depth exceeded");
    }
    skipWhitespace();
    if (atEnd()) {
      fail("unexpected end of input");
    }

    switch (peek()) {
      case '{':
        return parseObject(depth);
      case '[':
        return parseArray(depth);
      case '"':
        return JsonValue(parseString());
      case 't':
        if (consumeLiteral("true")) return JsonValue(true);
        fail("invalid literal");
      case 'f':
        if (consumeLiteral("false")) return JsonValue(false);
        fail("invalid literal");
      case 'n':
        if (consumeLiteral("null")) return JsonValue();
        fail("invalid literal");
      default:
        return JsonValue(parseNumber());
    }
  }

  JsonValue parseObject(int depth) {
    expect('{');
    std::vector<JsonValue::Member> members;
    skipWhitespace();
    if (peek() == '}') {
      ++pos_;
      return JsonValue::makeObject(std::move(members));
    }
    while (true) {
      skipWhitespace();
      if (peek() != '"') {
        fail("object key must be a string");
      }
      std::string key = parseString();
      skipWhitespace();
      expect(':');
      members.emplace_back(std::move(key), parseValue(depth + 1));
      skipWhitespace();
      if (peek() == ',') {
        ++pos_;
        continue;
      }
      if (peek() == '}') {
        ++pos_;
        break;
      }
      fail("expected ',' or '}' in object");
    }
    return JsonValue::makeObject(std::move(members));
  }

  JsonValue parseArray(int depth) {
    expect('[');
    std::vector<JsonValue> items;
    skipWhitespace();
    if (peek() == ']') {
      ++pos_;
      return JsonValue::makeArray(std::move(items));
    }
    while (true) {
      items.push_back(parseValue(depth + 1));
      skipWhitespace();
      if (peek() == ',') {
        ++pos_;
        continue;
      }
      if (peek() == ']') {
        ++pos_;
        break;
      }
      fail("expected ',' or ']' in array");
    }
    return JsonValue::makeArray(std::move(items));
  }

  /// Decode a UTF-16 code point (possibly a surrogate pair) into UTF-8.
  void appendUtf8(std::string& out, unsigned int codepoint) const {
    if (codepoint < 0x80) {
      out.push_back(static_cast<char>(codepoint));
    } else if (codepoint < 0x800) {
      out.push_back(static_cast<char>(0xC0 | (codepoint >> 6)));
      out.push_back(static_cast<char>(0x80 | (codepoint & 0x3F)));
    } else if (codepoint < 0x10000) {
      out.push_back(static_cast<char>(0xE0 | (codepoint >> 12)));
      out.push_back(static_cast<char>(0x80 | ((codepoint >> 6) & 0x3F)));
      out.push_back(static_cast<char>(0x80 | (codepoint & 0x3F)));
    } else {
      out.push_back(static_cast<char>(0xF0 | (codepoint >> 18)));
      out.push_back(static_cast<char>(0x80 | ((codepoint >> 12) & 0x3F)));
      out.push_back(static_cast<char>(0x80 | ((codepoint >> 6) & 0x3F)));
      out.push_back(static_cast<char>(0x80 | (codepoint & 0x3F)));
    }
  }

  unsigned int parseHex4() {
    if (pos_ + 4 > text_.size()) {
      fail("truncated \\u escape");
    }
    unsigned int value = 0;
    for (int i = 0; i < 4; ++i) {
      const char c = text_[pos_++];
      value <<= 4;
      if (c >= '0' && c <= '9') {
        value |= static_cast<unsigned int>(c - '0');
      } else if (c >= 'a' && c <= 'f') {
        value |= static_cast<unsigned int>(c - 'a' + 10);
      } else if (c >= 'A' && c <= 'F') {
        value |= static_cast<unsigned int>(c - 'A' + 10);
      } else {
        fail("invalid hex digit in \\u escape");
      }
    }
    return value;
  }

  std::string parseString() {
    expect('"');
    std::string out;
    while (true) {
      if (atEnd()) {
        fail("unterminated string");
      }
      const char c = text_[pos_++];
      if (c == '"') {
        break;
      }
      if (c != '\\') {
        out.push_back(c);
        continue;
      }
      if (atEnd()) {
        fail("unterminated escape sequence");
      }
      const char escape = text_[pos_++];
      switch (escape) {
        case '"': out.push_back('"'); break;
        case '\\': out.push_back('\\'); break;
        case '/': out.push_back('/'); break;
        case 'b': out.push_back('\b'); break;
        case 'f': out.push_back('\f'); break;
        case 'n': out.push_back('\n'); break;
        case 'r': out.push_back('\r'); break;
        case 't': out.push_back('\t'); break;
        case 'u': {
          unsigned int codepoint = parseHex4();
          // Combine a surrogate pair if one follows.
          if (codepoint >= 0xD800 && codepoint <= 0xDBFF && pos_ + 1 < text_.size() &&
              text_[pos_] == '\\' && text_[pos_ + 1] == 'u') {
            pos_ += 2;
            const unsigned int low = parseHex4();
            if (low >= 0xDC00 && low <= 0xDFFF) {
              codepoint = 0x10000 + ((codepoint - 0xD800) << 10) + (low - 0xDC00);
            } else {
              appendUtf8(out, codepoint);
              codepoint = low;
            }
          }
          appendUtf8(out, codepoint);
          break;
        }
        default:
          fail("unknown escape sequence");
      }
    }
    return out;
  }

  double parseNumber() {
    const std::size_t start = pos_;
    if (peek() == '-' || peek() == '+') ++pos_;
    bool sawDigit = false;
    while (!atEnd() && std::isdigit(static_cast<unsigned char>(text_[pos_]))) {
      ++pos_;
      sawDigit = true;
    }
    if (!atEnd() && text_[pos_] == '.') {
      ++pos_;
      while (!atEnd() && std::isdigit(static_cast<unsigned char>(text_[pos_]))) {
        ++pos_;
        sawDigit = true;
      }
    }
    if (!sawDigit) {
      fail("invalid number");
    }
    if (!atEnd() && (text_[pos_] == 'e' || text_[pos_] == 'E')) {
      ++pos_;
      if (!atEnd() && (text_[pos_] == '-' || text_[pos_] == '+')) ++pos_;
      bool sawExponentDigit = false;
      while (!atEnd() && std::isdigit(static_cast<unsigned char>(text_[pos_]))) {
        ++pos_;
        sawExponentDigit = true;
      }
      if (!sawExponentDigit) {
        fail("invalid exponent");
      }
    }

    const std::string token = text_.substr(start, pos_ - start);
    try {
      return std::stod(token);
    } catch (const std::exception&) {
      fail("number out of range");
    }
  }

  const std::string& text_;
  std::size_t pos_ = 0;
};

}  // namespace

const JsonValue* JsonValue::find(const std::string& key) const noexcept {
  if (type_ != Type::Object) {
    return nullptr;
  }
  for (const Member& member : object_) {
    if (member.first == key) {
      return &member.second;
    }
  }
  return nullptr;
}

double JsonValue::numberOr(const std::string& key, double fallback) const noexcept {
  const JsonValue* value = find(key);
  return (value != nullptr && value->isNumber()) ? value->asNumber() : fallback;
}

std::string JsonValue::stringOr(const std::string& key, const std::string& fallback) const {
  const JsonValue* value = find(key);
  return (value != nullptr && value->isString()) ? value->asString() : fallback;
}

JsonValue JsonValue::makeArray(std::vector<JsonValue> items) {
  JsonValue value;
  value.type_ = Type::Array;
  value.array_ = std::move(items);
  return value;
}

JsonValue JsonValue::makeObject(std::vector<Member> members) {
  JsonValue value;
  value.type_ = Type::Object;
  value.object_ = std::move(members);
  return value;
}

JsonValue parseJson(const std::string& text) {
  Parser parser(text);
  return parser.parse();
}

JsonValue parseJsonFile(const std::string& path) {
  std::ifstream stream(path, std::ios::binary);
  if (!stream) {
    throw std::runtime_error("cannot open JSON file: " + path);
  }
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  return parseJson(buffer.str());
}

}  // namespace pdo
