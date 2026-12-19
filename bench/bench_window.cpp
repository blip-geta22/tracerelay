// Window-update micro-benchmark (Day 8). Generates a deterministic
// in-memory trace once, then times only the rolling-window update
// path (no CSV parsing, no disk I/O) for reference vs ring.
// Usage: bench_window <events> <window> <repeats>
// Prints one JSON object: median seconds per full pass per impl,
// plus the checksum both impls must agree on.
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <iostream>
#include <vector>

#include "replay.hpp"

int main(int argc, char** argv) {
  if (argc != 4) {
    std::cerr << "usage: bench_window <events> <window> <repeats>\n";
    return 2;
  }
  int64_t n = std::stoll(argv[1]);
  int64_t window = std::stoll(argv[2]);
  int repeats = std::stoi(argv[3]);

  std::vector<tracerelay::Event> events;
  events.reserve(static_cast<size_t>(n));
  uint32_t state = 12345;
  for (int64_t i = 0; i < n; ++i) {
    state = state * 1664525u + 1013904223u;
    tracerelay::Event e;
    e.seq = i;
    e.observed_ms = i * 100;
    e.value = static_cast<int64_t>((state >> 16) % 1024);
    events.push_back(e);
  }

  auto time_impl = [&](bool ring, int64_t& checksum) {
    std::vector<double> secs;
    for (int r = 0; r < repeats; ++r) {
      auto t0 = std::chrono::steady_clock::now();
      auto stats = ring ? tracerelay::ComputeWindowRing(events, window)
                        : tracerelay::ComputeWindowReference(events, window);
      auto t1 = std::chrono::steady_clock::now();
      checksum = stats.checksum;
      secs.push_back(std::chrono::duration<double>(t1 - t0).count());
    }
    std::sort(secs.begin(), secs.end());
    return secs[secs.size() / 2];  // median
  };

  int64_t ref_checksum = 0, ring_checksum = 0;
  double ref_s = time_impl(false, ref_checksum);
  double ring_s = time_impl(true, ring_checksum);
  if (ref_checksum != ring_checksum) {
    std::cerr << "parity failure: checksums differ\n";
    return 1;
  }
  std::cout << "{\"events\": " << n << ", \"window\": " << window
            << ", \"repeats\": " << repeats
            << ", \"checksum\": " << ref_checksum
            << ", \"reference_median_s\": " << ref_s
            << ", \"ring_median_s\": " << ring_s << "}\n";
  return 0;
}
