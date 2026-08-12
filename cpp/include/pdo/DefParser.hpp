// Reads cell coordinates out of a DEF (Design Exchange Format) file.
//
// DEF is what a place-and-route tool writes to record where everything
// physically sits. Only the parts needed for geometry analysis are parsed:
//
//   UNITS DISTANCE MICRONS 2000 ;          <- database units per micron
//   DIEAREA ( 0 0 ) ( 71510 71510 ) ;      <- chip outline
//   COMPONENTS 1068 ;
//       - _496_ INV_X1 + PLACED ( 12345 6789 ) N ;
//   END COMPONENTS
//
// Routing geometry, vias, and the NETS section are skipped: connectivity comes
// from the Verilog netlist, which is the authoritative logical description.

#ifndef PDO_DEF_PARSER_HPP
#define PDO_DEF_PARSER_HPP

#include <stdexcept>
#include <string>
#include <unordered_map>
#include <utility>

namespace pdo {

class DefParseError : public std::runtime_error {
public:
  explicit DefParseError(const std::string& message) : std::runtime_error(message) {}
};

/// A rectangle in micrometres.
struct DieArea {
  double minX = 0.0;
  double minY = 0.0;
  double maxX = 0.0;
  double maxY = 0.0;

  double width() const noexcept { return maxX - minX; }
  double height() const noexcept { return maxY - minY; }
  double area() const noexcept { return width() * height(); }
  bool valid() const noexcept { return maxX > minX && maxY > minY; }
};

/// Placement data extracted from a DEF.
struct DefPlacement {
  std::string designName;
  double unitsPerMicron = 1.0;
  DieArea die;
  /// Instance name (backslash-normalised) -> (x, y) in micrometres.
  std::unordered_map<std::string, std::pair<double, double>> positions;
  /// Instance name -> library cell type, so fillers can be identified.
  std::unordered_map<std::string, std::string> types;

  std::size_t componentCount() const noexcept { return positions.size(); }
};

DefPlacement parseDef(const std::string& text);
DefPlacement parseDefFile(const std::string& path);

}  // namespace pdo

#endif  // PDO_DEF_PARSER_HPP
