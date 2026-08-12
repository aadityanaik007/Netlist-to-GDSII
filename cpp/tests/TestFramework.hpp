// A ~100-line test framework.
//
// Why not GoogleTest or Catch2: this project needs test registration,
// assertions, and a pass/fail exit code. That is genuinely small, and vendoring
// a framework would mean either a checked-in third-party source tree (which the
// project explicitly avoids) or a network fetch during the build. CTest already
// provides the runner and reporting, so this only has to supply the assertions.

#ifndef PDO_TEST_FRAMEWORK_HPP
#define PDO_TEST_FRAMEWORK_HPP

#include <cmath>
#include <functional>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

namespace pdotest {

struct TestCase {
  std::string name;
  std::function<void()> body;
};

/// Thrown by a failing assertion; caught by the runner so one failure does not
/// stop the remaining tests.
class AssertionFailure : public std::exception {
public:
  explicit AssertionFailure(std::string message) : message_(std::move(message)) {}
  const char* what() const noexcept override { return message_.c_str(); }

private:
  std::string message_;
};

inline std::vector<TestCase>& registry() {
  static std::vector<TestCase> tests;
  return tests;
}

struct Registrar {
  Registrar(const std::string& name, std::function<void()> body) {
    registry().push_back({name, std::move(body)});
  }
};

inline int runAll(const std::string& suiteName) {
  std::size_t passed = 0;
  std::vector<std::string> failures;

  for (const TestCase& test : registry()) {
    try {
      test.body();
      ++passed;
      std::cout << "  [ PASS ] " << test.name << "\n";
    } catch (const AssertionFailure& failure) {
      failures.push_back(test.name);
      std::cout << "  [ FAIL ] " << test.name << "\n         " << failure.what() << "\n";
    } catch (const std::exception& exception) {
      failures.push_back(test.name);
      std::cout << "  [ FAIL ] " << test.name << "\n         unexpected exception: "
                << exception.what() << "\n";
    }
  }

  std::cout << suiteName << ": " << passed << "/" << registry().size() << " passed\n";
  if (!failures.empty()) {
    std::cout << "failed:\n";
    for (const std::string& name : failures) {
      std::cout << "  - " << name << "\n";
    }
    return 1;
  }
  return 0;
}

}  // namespace pdotest

#define PDO_CONCAT_INNER(a, b) a##b
#define PDO_CONCAT(a, b) PDO_CONCAT_INNER(a, b)

/// Define a test case. Registration happens at static-init time.
#define TEST_CASE(name)                                                          \
  static void PDO_CONCAT(pdo_test_, __LINE__)();                                 \
  static const ::pdotest::Registrar PDO_CONCAT(pdo_registrar_, __LINE__)(        \
      name, PDO_CONCAT(pdo_test_, __LINE__));                                    \
  static void PDO_CONCAT(pdo_test_, __LINE__)()

#define PDO_FAIL(message)                                                        \
  do {                                                                           \
    std::ostringstream pdo_oss;                                                   \
    pdo_oss << __FILE__ << ":" << __LINE__ << ": " << (message);                  \
    throw ::pdotest::AssertionFailure(pdo_oss.str());                             \
  } while (false)

#define CHECK(condition)                                                         \
  do {                                                                           \
    if (!(condition)) {                                                          \
      PDO_FAIL("CHECK failed: " #condition);                                     \
    }                                                                            \
  } while (false)

#define CHECK_EQ(actual, expected)                                               \
  do {                                                                           \
    const auto pdo_actual = (actual);                                            \
    const auto pdo_expected = (expected);                                        \
    if (!(pdo_actual == pdo_expected)) {                                         \
      std::ostringstream pdo_msg;                                                 \
      pdo_msg << "CHECK_EQ failed: " #actual " == " #expected "\n           got: " \
              << pdo_actual << "\n      expected: " << pdo_expected;              \
      PDO_FAIL(pdo_msg.str());                                                   \
    }                                                                            \
  } while (false)

#define CHECK_NEAR(actual, expected, tolerance)                                  \
  do {                                                                           \
    const double pdo_actual = static_cast<double>(actual);                       \
    const double pdo_expected = static_cast<double>(expected);                   \
    if (std::fabs(pdo_actual - pdo_expected) > (tolerance)) {                    \
      std::ostringstream pdo_msg;                                                 \
      pdo_msg << "CHECK_NEAR failed: " #actual "\n           got: " << pdo_actual \
              << "\n      expected: " << pdo_expected << " +/- " << (tolerance);  \
      PDO_FAIL(pdo_msg.str());                                                   \
    }                                                                            \
  } while (false)

/// Assert that `expression` throws `ExceptionType`.
#define CHECK_THROWS_AS(expression, ExceptionType)                               \
  do {                                                                           \
    bool pdo_threw = false;                                                      \
    try {                                                                        \
      (void)(expression);                                                        \
    } catch (const ExceptionType&) {                                             \
      pdo_threw = true;                                                          \
    } catch (...) {                                                              \
      PDO_FAIL("CHECK_THROWS_AS: " #expression " threw the wrong type");         \
    }                                                                            \
    if (!pdo_threw) {                                                            \
      PDO_FAIL("CHECK_THROWS_AS: " #expression " did not throw " #ExceptionType); \
    }                                                                            \
  } while (false)

#define PDO_TEST_MAIN(suiteName)                                                 \
  int main() {                                                                   \
    std::cout << "== " << (suiteName) << " ==\n";                                \
    return ::pdotest::runAll(suiteName);                                         \
  }

#endif  // PDO_TEST_FRAMEWORK_HPP
