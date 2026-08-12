// Fixed-width text table rendering for terminal output.

#ifndef PDO_TABLE_HPP
#define PDO_TABLE_HPP

#include <cstddef>
#include <string>
#include <vector>

namespace pdo {

enum class Align { Left, Right };

/// A simple auto-sizing text table.
///
/// Column widths are computed from the content, so a table stays readable
/// whether experiment ids are short or long. Deliberately minimal: no colour,
/// no box-drawing characters, so output pastes cleanly into a terminal, a log,
/// or a README.
class TextTable {
public:
  void addColumn(std::string header, Align align = Align::Left);

  /// Append a row. Cells beyond the column count are ignored; missing trailing
  /// cells render as empty.
  void addRow(std::vector<std::string> cells);

  /// Draw a horizontal rule below the most recently added row.
  void addSeparator();

  std::string render() const;

  std::size_t columnCount() const noexcept { return columns_.size(); }
  std::size_t rowCount() const noexcept { return rows_.size(); }

private:
  struct Column {
    std::string header;
    Align align = Align::Left;
  };

  std::vector<Column> columns_;
  std::vector<std::vector<std::string>> rows_;
  std::vector<std::size_t> separatorsAfter_;
};

/// Format a double with a fixed number of decimals.
std::string formatNumber(double value, int decimals);

/// Format a value that may be absent, rendering "-" when it is.
std::string formatOptional(bool present, double value, int decimals);

}  // namespace pdo

#endif  // PDO_TABLE_HPP
