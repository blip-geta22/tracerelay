// tracerelay-replay CLI (Day 2-6). --impl reference rescans the
// rolling window; --impl ring uses the O(1) ring buffer. Incident
// detection is shared, so both reports must agree except impl.
// Exit codes: 0 = replay ran, 2 = invalid input or usage.
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>

#include "replay.hpp"

namespace {

std::string ReadFile(const std::string& path) {
  std::ifstream in(path, std::ios::binary);
  if (!in) throw std::runtime_error("cannot open file: " + path);
  std::ostringstream ss;
  ss << in.rdbuf();
  return ss.str();
}

int64_t ParseEndMs(const std::string& text) {
  if (text.empty() || (text.size() > 1 && text[0] == '0')) {
    throw std::runtime_error("--end-ms must be a canonical nonnegative integer");
  }
  int64_t value = 0;
  for (char c : text) {
    if (c < '0' || c > '9') throw std::runtime_error("--end-ms must be a nonnegative integer");
    value = value * 10 + (c - '0');
    if (value > 2147483647LL) throw std::runtime_error("--end-ms too large");
  }
  return value;
}

}  // namespace

int main(int argc, char** argv) {
  std::string input, config_path, impl = "reference", output;
  int64_t end_ms = -1;
  for (int i = 1; i < argc; ++i) {
    std::string arg = argv[i];
    auto next = [&](const std::string& flag) -> std::string {
      if (i + 1 >= argc) throw std::runtime_error("missing value for " + flag);
      return argv[++i];
    };
    try {
      if (arg == "--input") input = next(arg);
      else if (arg == "--config") config_path = next(arg);
      else if (arg == "--impl") impl = next(arg);
      else if (arg == "--output") output = next(arg);
      else if (arg == "--end-ms") end_ms = ParseEndMs(next(arg));
      else throw std::runtime_error("unknown argument: " + arg);
    } catch (const std::exception& e) {
      std::cerr << "error: " << e.what() << "\n";
      return 2;
    }
  }
  if (input.empty() || config_path.empty() || end_ms < 0) {
    std::cerr << "usage: tracerelay-replay --input trace.csv --end-ms 1000 "
                 "--config rules.conf [--impl reference|ring] [--output report.json]\n";
    return 2;
  }
  if (impl != "reference" && impl != "ring") {
    std::cerr << "error: --impl must be reference or ring, got '" << impl << "'\n";
    return 2;
  }
  try {
    std::string raw = ReadFile(input);
    auto events = tracerelay::ParseEventsCsv(raw);
    auto rules = tracerelay::ParseRules(ReadFile(config_path));
    if (!events.empty() && events.back().observed_ms > end_ms) {
      throw std::runtime_error("last observed_ms is after --end-ms");
    }
    auto incidents = tracerelay::DetectIncidents(events, end_ms, rules);
    auto window = (impl == "ring")
                      ? tracerelay::ComputeWindowRing(events, rules.window_samples)
                      : tracerelay::ComputeWindowReference(events, rules.window_samples);
    std::string report = tracerelay::ReportJson(
        events, incidents, end_ms, rules, impl, tracerelay::Sha256Hex(raw),
        &window);
    if (output.empty()) {
      std::cout << report;
    } else {
      std::ofstream out(output, std::ios::binary);
      if (!out) throw std::runtime_error("cannot write file: " + output);
      out << report;
    }
    return 0;
  } catch (const std::exception& e) {
    std::cerr << "error: " << e.what() << "\n";
    return 2;
  }
}
