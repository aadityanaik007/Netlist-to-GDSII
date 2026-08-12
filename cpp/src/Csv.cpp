#include "pdo/Csv.hpp"

#include <algorithm>
#include <cctype>
#include <cstdlib>
#include <fstream>
#include <sstream>

namespace pdo {
namespace {

std::string trim(const std::string& text) {
  const auto notSpace = [](unsigned char c) { return std::isspace(c) == 0; };
  const auto begin = std::find_if(text.begin(), text.end(), notSpace);
  const auto end = std::find_if(text.rbegin(), text.rend(), notSpace).base();
  return begin < end ? std::string(begin, end) : std::string();
}

}  // namespace

std::optional<double> parseNumber(const std::string& text) {
  const std::string trimmed = trim(text);
  if (trimmed.empty()) {
    return std::nullopt;
  }
  // strtod is used rather than stod so that a partially-numeric cell such as
  // "12abc" is rejected instead of silently truncated to 12.
  const char* begin = trimmed.c_str();
  char* end = nullptr;
  const double value = std::strtod(begin, &end);
  if (end == begin || *end != '\0') {
    return std::nullopt;
  }
  return value;
}

std::vector<std::string> splitCsvLine(const std::string& line) {
  std::vector<std::string> fields;
  std::string current;
  bool inQuotes = false;

  for (std::size_t i = 0; i < line.size(); ++i) {
    const char c = line[i];
    if (inQuotes) {
      if (c == '"') {
        // A doubled quote inside a quoted field is a literal quote.
        if (i + 1 < line.size() && line[i + 1] == '"') {
          current.push_back('"');
          ++i;
        } else {
          inQuotes = false;
        }
      } else {
        current.push_back(c);
      }
    } else if (c == '"') {
      inQuotes = true;
    } else if (c == ',') {
      fields.push_back(current);
      current.clear();
    } else if (c != '\r') {
      current.push_back(c);
    }
  }
  fields.push_back(current);
  return fields;
}

std::optional<std::string> CsvRow::get(const std::string& column) const {
  if (!header_) {
    return std::nullopt;
  }
  const auto it = std::find(header_->begin(), header_->end(), column);
  if (it == header_->end()) {
    return std::nullopt;
  }
  const auto index = static_cast<std::size_t>(std::distance(header_->begin(), it));
  if (index >= fields_.size()) {
    return std::nullopt;
  }
  return fields_[index];
}

std::optional<double> CsvRow::getNumber(const std::string& column) const {
  const std::optional<std::string> text = get(column);
  if (!text.has_value()) {
    return std::nullopt;
  }
  return parseNumber(*text);
}

const std::vector<std::string>& CsvTable::header() const {
  static const std::vector<std::string> kEmpty;
  return header_ ? *header_ : kEmpty;
}

bool CsvTable::hasColumn(const std::string& name) const {
  const std::vector<std::string>& columns = header();
  return std::find(columns.begin(), columns.end(), name) != columns.end();
}

CsvTable CsvTable::parse(const std::string& text) {
  CsvTable table;
  std::istringstream stream(text);
  std::string line;

  // Header.
  std::vector<std::string> columns;
  while (std::getline(stream, line)) {
    if (!trim(line).empty()) {
      columns = splitCsvLine(line);
      break;
    }
  }
  if (columns.empty()) {
    throw CsvParseError("CSV has no header row");
  }
  table.header_ = std::make_shared<const std::vector<std::string>>(std::move(columns));

  // Rows. Each row shares ownership of the header, so rows stay valid even if
  // the table is moved or a row outlives the table it came from.
  while (std::getline(stream, line)) {
    if (trim(line).empty()) {
      continue;
    }
    table.rows_.emplace_back(table.header_, splitCsvLine(line));
  }
  return table;
}

CsvTable CsvTable::parseFile(const std::string& path) {
  std::ifstream stream(path, std::ios::binary);
  if (!stream) {
    throw CsvParseError("cannot open CSV file: " + path);
  }
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  return parse(buffer.str());
}

}  // namespace pdo
