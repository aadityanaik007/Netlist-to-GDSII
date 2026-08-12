# Each suite is its own executable and its own CTest test, so a crash in one
# cannot hide the results of the others.

set(PDO_TEST_SUITES
  test_json
  test_csv
  test_scoring
  test_netlist
)

foreach(suite IN LISTS PDO_TEST_SUITES)
  add_executable(${suite} ${suite}.cpp)
  target_link_libraries(${suite} PRIVATE pdo_core)
  target_include_directories(${suite} PRIVATE ${CMAKE_CURRENT_SOURCE_DIR})
  add_test(NAME ${suite} COMMAND ${suite})
endforeach()

# The scoring model exists twice: as ScoringConfig::defaults() in C++, and as
# configs/weights.json for users who want to re-prioritise. Handing the repo root
# to the test lets it assert the two agree, so they cannot silently drift apart.
target_compile_definitions(test_scoring PRIVATE
  PDO_REPO_ROOT="${CMAKE_CURRENT_SOURCE_DIR}/../.."
)
