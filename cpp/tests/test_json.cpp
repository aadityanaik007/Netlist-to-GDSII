#include "TestFramework.hpp"
#include "pdo/Json.hpp"

using pdo::JsonParseError;
using pdo::JsonValue;
using pdo::parseJson;

TEST_CASE("parses scalars") {
  CHECK(parseJson("null").isNull());
  CHECK_EQ(parseJson("true").asBool(), true);
  CHECK_EQ(parseJson("false").asBool(), false);
  CHECK_NEAR(parseJson("42").asNumber(), 42.0, 1e-12);
  CHECK_NEAR(parseJson("-3.5e2").asNumber(), -350.0, 1e-9);
  CHECK_EQ(parseJson("\"hello\"").asString(), std::string("hello"));
}

TEST_CASE("parses nested objects and arrays") {
  const JsonValue value = parseJson(R"({"a": [1, 2, {"b": "c"}], "d": null})");
  CHECK(value.isObject());
  CHECK_EQ(value.size(), std::size_t(2));

  const JsonValue* a = value.find("a");
  CHECK(a != nullptr);
  CHECK(a->isArray());
  CHECK_EQ(a->size(), std::size_t(3));
  CHECK_NEAR(a->items()[1].asNumber(), 2.0, 1e-12);
  CHECK_EQ(a->items()[2].find("b")->asString(), std::string("c"));
  CHECK(value.find("d")->isNull());
  CHECK(value.find("missing") == nullptr);
}

TEST_CASE("handles string escapes including unicode") {
  CHECK_EQ(parseJson(R"("line\nbreak")").asString(), std::string("line\nbreak"));
  CHECK_EQ(parseJson(R"("quote\"inside")").asString(), std::string("quote\"inside"));
  CHECK_EQ(parseJson(R"("back\\slash")").asString(), std::string("back\\slash"));
  // U+00E9 encodes to two UTF-8 bytes.
  CHECK_EQ(parseJson(R"("é")").asString(), std::string("\xC3\xA9"));
}

TEST_CASE("empty containers are valid") {
  CHECK_EQ(parseJson("{}").size(), std::size_t(0));
  CHECK_EQ(parseJson("[]").size(), std::size_t(0));
  CHECK(parseJson("{}").isObject());
  CHECK(parseJson("[]").isArray());
}

TEST_CASE("ignores surrounding whitespace") {
  CHECK_NEAR(parseJson("  \n\t 7 \r\n ").asNumber(), 7.0, 1e-12);
}

// --- malformed input -------------------------------------------------------

TEST_CASE("rejects truncated input") {
  CHECK_THROWS_AS(parseJson("{\"a\":"), JsonParseError);
  CHECK_THROWS_AS(parseJson("[1, 2"), JsonParseError);
  CHECK_THROWS_AS(parseJson("\"unterminated"), JsonParseError);
  CHECK_THROWS_AS(parseJson(""), JsonParseError);
}

TEST_CASE("rejects structural errors") {
  CHECK_THROWS_AS(parseJson("{a: 1}"), JsonParseError);       // unquoted key
  CHECK_THROWS_AS(parseJson("{\"a\" 1}"), JsonParseError);    // missing colon
  CHECK_THROWS_AS(parseJson("[1 2]"), JsonParseError);        // missing comma
  CHECK_THROWS_AS(parseJson("{\"a\":1} extra"), JsonParseError);
  CHECK_THROWS_AS(parseJson("tru"), JsonParseError);
  CHECK_THROWS_AS(parseJson("-"), JsonParseError);
  CHECK_THROWS_AS(parseJson("1e"), JsonParseError);
}

TEST_CASE("rejects unbounded nesting rather than overflowing the stack") {
  // Deeper than the parser's depth cap; must raise, not crash.
  std::string deep(5000, '[');
  CHECK_THROWS_AS(parseJson(deep), JsonParseError);
}

TEST_CASE("error carries a useful offset") {
  bool caught = false;
  try {
    parseJson("{\"a\": 1, \"b\": }");
  } catch (const JsonParseError& error) {
    caught = true;
    CHECK(error.offset() > 0);
  }
  CHECK(caught);
}

TEST_CASE("accessors fall back safely on wrong types") {
  const JsonValue value = parseJson(R"({"n": 5, "s": "text"})");
  CHECK_NEAR(value.numberOr("n", -1.0), 5.0, 1e-12);
  CHECK_NEAR(value.numberOr("s", -1.0), -1.0, 1e-12);     // wrong type -> fallback
  CHECK_NEAR(value.numberOr("absent", -1.0), -1.0, 1e-12);
  CHECK_EQ(value.stringOr("s", "x"), std::string("text"));
  CHECK_EQ(value.stringOr("n", "x"), std::string("x"));
}

PDO_TEST_MAIN("json")
