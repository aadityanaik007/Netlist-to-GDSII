// Minimal, dependency-free JSON reader.
//
// Why hand-rolled instead of a library: the project only needs to read two small,
// self-produced files (the metrics dump and the weights config). Vendoring a
// third-party JSON library would add a build dependency and a checked-in
// third-party source tree for perhaps 200 lines of work. A recursive-descent
// parser is also a better demonstration of the parsing and data-structure skills
// this project is meant to show.
//
// Scope: reads the full JSON grammar (RFC 8259) except that numbers are always
// stored as double, which is exactly what the metrics pipeline needs.

#ifndef PDO_JSON_HPP
#define PDO_JSON_HPP

#include <cstddef>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace pdo {

/// Thrown when input is not well-formed JSON. Carries a byte offset so callers
/// can point the user at the problem.
class JsonParseError : public std::runtime_error {
public:
  JsonParseError(const std::string& message, std::size_t offset)
      : std::runtime_error(message + " (at offset " + std::to_string(offset) + ")"),
        offset_(offset) {}

  std::size_t offset() const noexcept { return offset_; }

private:
  std::size_t offset_;
};

/// An immutable-by-convention JSON node.
///
/// Object members are stored as a vector of key/value pairs rather than a
/// std::map for two reasons: it preserves document order (useful when echoing
/// config back to the user), and std::vector is guaranteed to support an
/// incomplete element type, which a recursive node like this one requires.
/// Lookup is linear, which is irrelevant for objects of this size.
class JsonValue {
public:
  enum class Type { Null, Bool, Number, String, Array, Object };

  using Member = std::pair<std::string, JsonValue>;

  JsonValue() = default;
  explicit JsonValue(bool value) : type_(Type::Bool), bool_(value) {}
  explicit JsonValue(double value) : type_(Type::Number), number_(value) {}
  explicit JsonValue(std::string value) : type_(Type::String), string_(std::move(value)) {}

  Type type() const noexcept { return type_; }
  bool isNull() const noexcept { return type_ == Type::Null; }
  bool isBool() const noexcept { return type_ == Type::Bool; }
  bool isNumber() const noexcept { return type_ == Type::Number; }
  bool isString() const noexcept { return type_ == Type::String; }
  bool isArray() const noexcept { return type_ == Type::Array; }
  bool isObject() const noexcept { return type_ == Type::Object; }

  bool asBool(bool fallback = false) const noexcept {
    return type_ == Type::Bool ? bool_ : fallback;
  }
  double asNumber(double fallback = 0.0) const noexcept {
    return type_ == Type::Number ? number_ : fallback;
  }
  const std::string& asString() const noexcept { return string_; }

  const std::vector<JsonValue>& items() const noexcept { return array_; }
  const std::vector<Member>& members() const noexcept { return object_; }

  /// Object lookup. Returns nullptr when absent or when this is not an object,
  /// so callers distinguish "missing" from "present but null".
  const JsonValue* find(const std::string& key) const noexcept;

  /// Convenience accessors that fall back rather than throw. Used for optional
  /// config fields where a sensible default exists.
  double numberOr(const std::string& key, double fallback) const noexcept;
  std::string stringOr(const std::string& key, const std::string& fallback) const;

  std::size_t size() const noexcept {
    if (type_ == Type::Array) return array_.size();
    if (type_ == Type::Object) return object_.size();
    return 0;
  }

  // Builders used by the parser and by tests.
  static JsonValue makeArray(std::vector<JsonValue> items);
  static JsonValue makeObject(std::vector<Member> members);

private:
  Type type_ = Type::Null;
  bool bool_ = false;
  double number_ = 0.0;
  std::string string_;
  std::vector<JsonValue> array_;
  std::vector<Member> object_;
};

/// Parse a complete JSON document. Throws JsonParseError on malformed input.
JsonValue parseJson(const std::string& text);

/// Read and parse a file. Throws std::runtime_error if the file cannot be read.
JsonValue parseJsonFile(const std::string& path);

}  // namespace pdo

#endif  // PDO_JSON_HPP
