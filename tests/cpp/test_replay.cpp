// Day 2 C++ tests: reference stall detector edge semantics.
// No test framework dependency; failures print and exit nonzero.
#include <cassert>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

#include "replay.hpp"

using tracerelay::DetectStalls;
using tracerelay::Event;
using tracerelay::ParseEventsCsv;
using tracerelay::ParseRules;

static int failures = 0;
#define CHECK(cond)                                                     \
  do {                                                                  \
    if (!(cond)) {                                                      \
      std::cerr << "FAIL line " << __LINE__ << ": " #cond "\n";         \
      ++failures;                                                       \
    }                                                                   \
  } while (0)

static std::vector<Event> Trace(std::vector<int64_t> times) {
  std::vector<Event> events;
  int64_t seq = 0;
  for (int64_t t : times) {
    Event e;
    e.session_id = "s";
    e.device_id = "d";
    e.seq = seq++;
    e.device_elapsed_ms = t;
    e.observed_ms = t;
    e.value = 100;
    events.push_back(e);
  }
  return events;
}

int main() {
  // Golden trace: gap 200 -> 600 with stall_ms=300 opens at 500.
  auto golden = DetectStalls(Trace({0, 100, 200, 600, 700, 800}), 1000, 300);
  CHECK(golden.size() == 1);
  CHECK(golden[0].type == "stall");
  CHECK(golden[0].start_ms == 500);
  CHECK(golden[0].end_ms == 600);
  CHECK(golden[0].open_at_end == false);

  // Candidate with stall_ms=450 misses the golden stall entirely.
  CHECK(DetectStalls(Trace({0, 100, 200, 600, 700, 800}), 1000, 450).empty());

  // Exact-deadline arrival is on time, not a stall.
  CHECK(DetectStalls(Trace({0, 100, 200, 500, 600}), 700, 300).empty());

  // One ms past the deadline is a stall opening at the deadline.
  auto late = DetectStalls(Trace({0, 200, 501}), 600, 300);
  CHECK(late.size() == 1 && late[0].start_ms == 500 && late[0].end_ms == 501);

  // Open tail: silence after last sample until capture end.
  auto tail = DetectStalls(Trace({0, 100, 200}), 1000, 300);
  CHECK(tail.size() == 1);
  CHECK(tail[0].start_ms == 500 && tail[0].end_ms == 1000 && tail[0].open_at_end);

  // No tail stall when capture ends before the deadline.
  CHECK(DetectStalls(Trace({0, 100, 200}), 499, 300).empty());

  // Empty trace and single sample: no made-up incident.
  CHECK(DetectStalls({}, 1000, 300).empty());
  CHECK(DetectStalls(Trace({0}), 200, 300).empty());

  // No stall inferred before the first sample, however late it is.
  CHECK(DetectStalls(Trace({900, 1000}), 1000, 300).empty());

  // Parser: valid CSV, duplicate seq and backwards time rejected.
  const std::string header =
      "session_id,device_id,seq,device_elapsed_ms,observed_ms,value\n";
  auto parsed = ParseEventsCsv(header + "s,d,0,0,0,100\ns,d,2,100,100,110\n");
  CHECK(parsed.size() == 2 && parsed[1].seq == 2);
  bool threw = false;
  try {
    ParseEventsCsv(header + "s,d,0,0,0,100\ns,d,0,100,100,110\n");
  } catch (const std::runtime_error&) { threw = true; }
  CHECK(threw);
  threw = false;
  try {
    ParseEventsCsv(header + "s,d,0,600,600,100\ns,d,1,200,200,110\n");
  } catch (const std::runtime_error&) { threw = true; }
  CHECK(threw);
  threw = false;
  try {
    ParseEventsCsv(header + "s,d,01,0,0,100\n");  // leading zero
  } catch (const std::runtime_error&) { threw = true; }
  CHECK(threw);

  // Rules: unknown keys and missing keys rejected.
  auto rules = ParseRules("stall_ms=300\nflatline_samples=4\nwindow_samples=3\n");
  CHECK(rules.stall_ms == 300 && rules.flatline_samples == 4);
  threw = false;
  try {
    ParseRules("stall_ms=300\nbogus=1\nflatline_samples=4\nwindow_samples=3\n");
  } catch (const std::runtime_error&) { threw = true; }
  CHECK(threw);

  if (failures == 0) std::cout << "all C++ replay tests passed\n";
  return failures == 0 ? 0 : 1;
}
