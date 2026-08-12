cmake_minimum_required(VERSION 3.16)
project(pdo LANGUAGES CXX
        DESCRIPTION "Analysis engines for the Netlist-to-GDSII Physical Design Optimizer")

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
endif()

# Warnings are kept strict: this codebase is small enough that there is no excuse
# for ignoring them, and -Wconversion in particular catches the silent
# size_t/int/double mixups that plague geometry code.
if(MSVC)
  add_compile_options(/W4 /permissive-)
else()
  add_compile_options(-Wall -Wextra -Wpedantic -Wshadow -Wnon-virtual-dtor)
endif()

option(PDO_BUILD_TESTS "Build the unit tests" ON)
option(PDO_SANITIZE "Build with address+UB sanitizers (debugging)" OFF)

if(PDO_SANITIZE AND NOT MSVC)
  add_compile_options(-fsanitize=address,undefined -fno-omit-frame-pointer -g)
  add_link_options(-fsanitize=address,undefined)
endif()

# ---------------------------------------------------------------------------
# Core library: everything except main(). Keeping the logic in a library is what
# lets both the applications and the unit tests link against identical code.
# ---------------------------------------------------------------------------
add_library(pdo_core STATIC
  src/Json.cpp
  src/Csv.cpp
  src/MetricSpec.cpp
  src/Candidate.cpp
  src/Normalizer.cpp
  src/Ranker.cpp
  src/Table.cpp
  src/Netlist.cpp
  src/VerilogParser.cpp
  src/DefParser.cpp
  src/NetlistAnalysis.cpp
)

target_include_directories(pdo_core PUBLIC
  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
)

# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------
add_executable(pd_analyzer apps/pd_analyzer.cpp)
target_link_libraries(pd_analyzer PRIVATE pdo_core)

add_executable(netlist_analyzer apps/netlist_analyzer.cpp)
target_link_libraries(netlist_analyzer PRIVATE pdo_core)

# Put binaries at the top of the build directory so the documented commands
# (cpp/build/pd_analyzer ...) work regardless of generator.
set_target_properties(pd_analyzer netlist_analyzer PROPERTIES
  RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}
)

# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
if(PDO_BUILD_TESTS)
  enable_testing()
  add_subdirectory(tests)
endif()
