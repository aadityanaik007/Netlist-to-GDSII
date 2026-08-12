#include "pdo/Table.hpp"

#include <algorithm>
#include <iomanip>
#include <sstream>

namespace pdo {
namespace {

constexpr std::size_t kGap = 2;  // spaces between columns

std::string pad(const std::string& text, std::size_t width, Align align) {
  if (text.size() >= width) {
    return text;
  }
  const std::string filler(width - text.size(), ' ');
  return align == Align::Right ? filler + text : text + filler;
}

}  // namespace

void TextTable::addColumn(std::string header, Align align) {
  columns_.push_back({std::move(header), align});
}

void TextTable::addRow(std::vector<std::string> cells) {
  cells.resize(columns_.size());
  rows_.push_back(std::move(cells));
}

void TextTable::addSeparator() { separatorsAfter_.push_back(rows_.size()); }

std::string TextTable::render() const {
  if (columns_.empty()) {
    return {};
  }

  std::vector<std::size_t> widths(columns_.size());
  for (std::size_t i = 0; i < columns_.size(); ++i) {
    widths[i] = columns_[i].header.size();
  }
  for (const std::vector<std::string>& row : rows_) {
    for (std::size_t i = 0; i < row.size() && i < widths.size(); ++i) {
      widths[i] = std::max(widths[i], row[i].size());
    }
  }

  std::size_t totalWidth = 0;
  for (std::size_t width : widths) {
    totalWidth += width + kGap;
  }
  totalWidth = totalWidth > kGap ? totalWidth - kGap : totalWidth;

  std::ostringstream out;

  for (std::size_t i = 0; i < columns_.size(); ++i) {
    if (i > 0) {
      out << std::string(kGap, ' ');
    }
    out << pad(columns_[i].header, widths[i], columns_[i].align);
  }
  out << '\n' << std::string(totalWidth, '-') << '\n';

  const auto hasSeparatorAfter = [this](std::size_t index) {
    return std::find(separatorsAfter_.begin(), separatorsAfter_.end(), index) !=
           separatorsAfter_.end();
  };

  for (std::size_t r = 0; r < rows_.size(); ++r) {
    for (std::size_t i = 0; i < columns_.size(); ++i) {
      if (i > 0) {
        out << std::string(kGap, ' ');
      }
      out << pad(rows_[r][i], widths[i], columns_[i].align);
    }
    out << '\n';
    if (hasSeparatorAfter(r + 1)) {
      out << std::string(totalWidth, '-') << '\n';
    }
  }
  return out.str();
}

std::string formatNumber(double value, int decimals) {
  std::ostringstream out;
  out << std::fixed << std::setprecision(decimals) << value;
  return out.str();
}

std::string formatOptional(bool present, double value, int decimals) {
  return present ? formatNumber(value, decimals) : std::string("-");
}

}  // namespace pdo
