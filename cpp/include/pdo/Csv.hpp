// Small RFC-4180-style CSV reader.
//
// The metrics pipeline writes both CSV and JSON; the analyzer accepts either so
// the CSV can be opened in a spreadsheet without a second export step.
//
// An empty field means "this metric was not measured", NOT zero. That
// distinction matters: a WNS of 0.0 means timing is met, whereas a missing WNS
// means the run never got far enough to know. CsvTable therefore returns
// std::optional<double> rather than defaulting to 0.

#ifndef PDO_CSV_HPP
#define PDO_CSV_HPP

#include <cstddef>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

namespace pdo {

class CsvParseError : public std::runtime_error {
public:
  explicit CsvParseError(const std::string& message) : std::runtime_error(message) {}
};

/// Column names, shared by every row of a table.
///
/// This is a shared_ptr rather than a raw pointer back into the owning CsvTable
/// on purpose: a raw pointer would dangle the moment the table was copied or
/// moved (C++17 guarantees copy elision only for prvalues, not for named
/// returns), which is a subtle use-after-free waiting to happen. Sharing the
/// header costs one allocation per table and makes CsvRow independently valid.
using CsvHeader = std::shared_ptr<const std::vector<std::string>>;

/// One parsed CSV row, addressable by column name.
class CsvRow {
public:
  CsvRow(CsvHeader header, std::vector<std::string> fields)
      : header_(std::move(header)), fields_(std::move(fields)) {}

  /// Raw text of a column, or nullopt if the column does not exist.
  std::optional<std::string> get(const std::string& column) const;

  /// Numeric value of a column. Returns nullopt when the column is absent, the
  /// cell is empty, or the text is not a number.
  std::optional<double> getNumber(const std::string& column) const;

  const std::vector<std::string>& fields() const noexcept { return fields_; }

private:
  CsvHeader header_;
  std::vector<std::string> fields_;
};

/// A whole CSV document: a header plus rows.
class CsvTable {
public:
  static CsvTable parse(const std::string& text);
  static CsvTable parseFile(const std::string& path);

  const std::vector<std::string>& header() const;
  const std::vector<CsvRow>& rows() const noexcept { return rows_; }
  bool hasColumn(const std::string& name) const;
  std::size_t size() const noexcept { return rows_.size(); }

private:
  CsvHeader header_;
  std::vector<CsvRow> rows_;
};

/// Split one CSV line into fields, honouring quotes and doubled quote escapes.
/// Exposed for unit testing.
std::vector<std::string> splitCsvLine(const std::string& line);

/// Parse a numeric cell. Returns nullopt for empty or non-numeric text.
std::optional<double> parseNumber(const std::string& text);

}  // namespace pdo

#endif  // PDO_CSV_HPP
