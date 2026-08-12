#include "TestFramework.hpp"
#include "pdo/Csv.hpp"

using pdo::CsvParseError;
using pdo::CsvTable;
using pdo::parseNumber;
using pdo::splitCsvLine;

TEST_CASE("splits simple lines") {
  const auto fields = splitCsvLine("a,b,c");
  CHECK_EQ(fields.size(), std::size_t(3));
  CHECK_EQ(fields[0], std::string("a"));
  CHECK_EQ(fields[2], std::string("c"));
}

TEST_CASE("preserves empty fields") {
  const auto fields = splitCsvLine("a,,c,");
  CHECK_EQ(fields.size(), std::size_t(4));
  CHECK_EQ(fields[1], std::string(""));
  CHECK_EQ(fields[3], std::string(""));
}

TEST_CASE("honours quoted fields and escaped quotes") {
  const auto fields = splitCsvLine(R"(a,"b,with,commas","say ""hi""")");
  CHECK_EQ(fields.size(), std::size_t(3));
  CHECK_EQ(fields[1], std::string("b,with,commas"));
  CHECK_EQ(fields[2], std::string("say \"hi\""));
}

TEST_CASE("parses a table and addresses cells by column name") {
  const CsvTable table = CsvTable::parse(
      "experiment_id,wns_ns,tns_ns\n"
      "util50,0.0,-1.5\n"
      "util60,-0.25,-9.0\n");
  CHECK_EQ(table.size(), std::size_t(2));
  CHECK(table.hasColumn("wns_ns"));
  CHECK(!table.hasColumn("nope"));
  CHECK_EQ(table.rows()[0].get("experiment_id").value(), std::string("util50"));
  CHECK_NEAR(table.rows()[1].getNumber("wns_ns").value(), -0.25, 1e-12);
}

TEST_CASE("empty cell means missing, not zero") {
  const CsvTable table = CsvTable::parse(
      "experiment_id,wns_ns\n"
      "a,\n"
      "b,0\n");
  // This distinction is the whole reason getNumber returns an optional: a run
  // that never measured WNS must not be treated as a run that met timing.
  CHECK(!table.rows()[0].getNumber("wns_ns").has_value());
  CHECK(table.rows()[1].getNumber("wns_ns").has_value());
  CHECK_NEAR(table.rows()[1].getNumber("wns_ns").value(), 0.0, 1e-12);
}

TEST_CASE("unknown column yields nullopt rather than throwing") {
  const CsvTable table = CsvTable::parse("a\n1\n");
  CHECK(!table.rows()[0].get("missing").has_value());
  CHECK(!table.rows()[0].getNumber("missing").has_value());
}

TEST_CASE("short rows do not read out of bounds") {
  const CsvTable table = CsvTable::parse("a,b,c\n1\n");
  CHECK_EQ(table.rows()[0].get("a").value(), std::string("1"));
  CHECK(!table.rows()[0].get("c").has_value());
}

TEST_CASE("rows outlive the table they came from") {
  // Guards the shared-header design: a raw pointer into CsvTable::header_ would
  // dangle here.
  std::vector<pdo::CsvRow> rows;
  {
    const CsvTable table = CsvTable::parse("a,b\n1,2\n");
    rows = table.rows();
  }
  CHECK_EQ(rows[0].get("b").value(), std::string("2"));
}

TEST_CASE("rejects a headerless document") {
  CHECK_THROWS_AS(CsvTable::parse(""), CsvParseError);
  CHECK_THROWS_AS(CsvTable::parse("\n\n"), CsvParseError);
}

TEST_CASE("rejects non-numeric text as a number") {
  CHECK(!parseNumber("").has_value());
  CHECK(!parseNumber("   ").has_value());
  CHECK(!parseNumber("abc").has_value());
  CHECK(!parseNumber("12abc").has_value());  // must not silently become 12
  CHECK_NEAR(parseNumber("  -1.5e3 ").value(), -1500.0, 1e-9);
}

TEST_CASE("skips blank lines between records") {
  const CsvTable table = CsvTable::parse("a\n1\n\n2\n");
  CHECK_EQ(table.size(), std::size_t(2));
}

PDO_TEST_MAIN("csv")
