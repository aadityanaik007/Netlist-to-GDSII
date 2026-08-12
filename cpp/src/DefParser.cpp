#include "pdo/DefParser.hpp"

#include <cstdlib>
#include <fstream>
#include <sstream>
#include <vector>

#include "pdo/VerilogParser.hpp"  // normalizeName

namespace pdo {
namespace {

std::vector<std::string> tokenize(const std::string& line) {
  std::vector<std::string> tokens;
  std::istringstream stream(line);
  std::string token;
  while (stream >> token) {
    tokens.push_back(token);
  }
  return tokens;
}

bool toDouble(const std::string& text, double& out) {
  const char* begin = text.c_str();
  char* end = nullptr;
  const double value = std::strtod(begin, &end);
  if (end == begin || *end != '\0') {
    return false;
  }
  out = value;
  return true;
}

}  // namespace

DefPlacement parseDef(const std::string& text) {
  DefPlacement placement;
  std::istringstream stream(text);
  std::string line;

  bool inComponents = false;
  // A COMPONENTS entry may wrap across lines; accumulate until its ';'.
  std::string pending;

  const auto flushComponent = [&placement](const std::string& statement) {
    // "- <instance> <cellType> + ... + PLACED ( x y ) <orient> ;"
    const std::vector<std::string> tokens = tokenize(statement);
    if (tokens.size() < 3 || tokens[0] != "-") {
      return;
    }
    const std::string instance = normalizeName(tokens[1]);
    const std::string cellType = normalizeName(tokens[2]);
    placement.types[instance] = cellType;

    for (std::size_t i = 3; i + 3 < tokens.size(); ++i) {
      // Both PLACED and FIXED carry coordinates; FIXED is used for cells that
      // must not move (e.g. pre-placed macros or tap cells).
      if (tokens[i] != "PLACED" && tokens[i] != "FIXED") {
        continue;
      }
      if (tokens[i + 1] != "(") {
        continue;
      }
      double x = 0.0;
      double y = 0.0;
      if (toDouble(tokens[i + 2], x) && toDouble(tokens[i + 3], y)) {
        placement.positions[instance] = {x, y};
      }
      break;
    }
  };

  while (std::getline(stream, line)) {
    if (inComponents) {
      if (line.find("END COMPONENTS") != std::string::npos) {
        inComponents = false;
        pending.clear();
        continue;
      }
      pending += ' ';
      pending += line;
      const std::size_t semicolon = pending.find(';');
      if (semicolon != std::string::npos) {
        flushComponent(pending.substr(0, semicolon));
        pending.erase(0, semicolon + 1);
      }
      continue;
    }

    const std::vector<std::string> tokens = tokenize(line);
    if (tokens.empty()) {
      continue;
    }

    if (tokens[0] == "COMPONENTS") {
      inComponents = true;
      pending.clear();
      continue;
    }
    if (tokens[0] == "DESIGN" && tokens.size() >= 2) {
      placement.designName = tokens[1];
      continue;
    }
    if (tokens[0] == "UNITS" && tokens.size() >= 4 && tokens[1] == "DISTANCE") {
      double units = 0.0;
      if (toDouble(tokens[3], units) && units > 0.0) {
        placement.unitsPerMicron = units;
      }
      continue;
    }
    if (tokens[0] == "DIEAREA" && tokens.size() >= 9) {
      // DIEAREA ( minx miny ) ( maxx maxy ) ;
      double values[4] = {0, 0, 0, 0};
      int found = 0;
      for (std::size_t i = 1; i < tokens.size() && found < 4; ++i) {
        if (tokens[i] == "(" || tokens[i] == ")") {
          continue;
        }
        double value = 0.0;
        if (toDouble(tokens[i], value)) {
          values[found++] = value;
        }
      }
      if (found == 4) {
        placement.die = {values[0], values[1], values[2], values[3]};
      }
      continue;
    }
  }

  if (placement.unitsPerMicron <= 0.0) {
    throw DefParseError("DEF has an invalid UNITS DISTANCE MICRONS value");
  }

  // Convert everything from database units to micrometres exactly once.
  const double scale = 1.0 / placement.unitsPerMicron;
  for (auto& entry : placement.positions) {
    entry.second.first *= scale;
    entry.second.second *= scale;
  }
  placement.die.minX *= scale;
  placement.die.minY *= scale;
  placement.die.maxX *= scale;
  placement.die.maxY *= scale;

  return placement;
}

DefPlacement parseDefFile(const std::string& path) {
  std::ifstream stream(path, std::ios::binary);
  if (!stream) {
    throw DefParseError("cannot open DEF file: " + path);
  }
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  return parseDef(buffer.str());
}

}  // namespace pdo
