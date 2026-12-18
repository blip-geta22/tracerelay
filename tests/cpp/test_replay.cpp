// Day 2-3 C++ tests: stall and flatline detector edge semantics.
// No test framework dependency; failures print and exit nonzero.
#include <cassert>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

#include "replay.hpp"

using tracerelay::DetectIncidents;
using tracerelay::DetectStalls;
using tracerelay::Rules;
using tracerelay::Sha256Hex;
using tracerelay::Event;
using tracerelay::ParseEventsCsv;
using tracerelay::ParseRules;
using tracerelay::ComputeWindowReference;
using tracerelay::ComputeWindowRing;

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

static std::vector<Event> TraceV(std::vector<int64_t> times,
                                 std::vector<int64_t> values) {
  auto events = Trace(times);
  for (size_t i = 0; i < events.size(); ++i) events[i].value = values[i];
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


  // Flatline: opens on the 4th identical sample (t=300), closes
  // when the value changes (t=500). Rules: stall 300, flatline 4.
  Rules frules;
  auto flat = DetectIncidents(
      TraceV({0, 100, 200, 300, 400, 500}, {7, 7, 7, 7, 7, 9}), 600, frules);
  CHECK(flat.size() == 1);
  CHECK(flat[0].type == "flatline");
  CHECK(flat[0].start_ms == 300 && flat[0].end_ms == 500);
  CHECK(flat[0].open_at_end == false);

  // Three identical samples never open a flatline (N=4).
  CHECK(DetectIncidents(TraceV({0, 100, 200, 300}, {7, 7, 7, 9}), 400, frules)
            .empty());

  // Flatline still open at capture end (before any tail stall).
  auto flat_open = DetectIncidents(
      TraceV({0, 100, 200, 300}, {7, 7, 7, 7}), 400, frules);
  CHECK(flat_open.size() == 1 && flat_open[0].open_at_end);
  CHECK(flat_open[0].start_ms == 300 && flat_open[0].end_ms == 400);

  // A stall ends an open flatline at the stall onset (300+300=600)
  // and resets the run: the post-gap sample has the same value but
  // counts as run length 1, so no second flatline opens.
  auto flat_stall = DetectIncidents(
      TraceV({0, 100, 200, 300, 1000, 1100, 1200}, {7, 7, 7, 7, 7, 7, 7}),
      1300, frules);
  CHECK(flat_stall.size() == 2);
  CHECK(flat_stall[0].type == "flatline");
  CHECK(flat_stall[0].start_ms == 300 && flat_stall[0].end_ms == 600);
  CHECK(flat_stall[0].open_at_end == false);
  CHECK(flat_stall[1].type == "stall");
  CHECK(flat_stall[1].start_ms == 600 && flat_stall[1].end_ms == 1000);

  // Tail stall also ends an open flatline at the stall onset.
  auto flat_tail = DetectIncidents(
      TraceV({0, 100, 200, 300}, {7, 7, 7, 7}), 1000, frules);
  CHECK(flat_tail.size() == 2);
  CHECK(flat_tail[0].type == "flatline" && flat_tail[0].end_ms == 600);
  CHECK(flat_tail[0].open_at_end == false);
  CHECK(flat_tail[1].type == "stall" && flat_tail[1].open_at_end);

  // Golden trace through the combined detector: stall only, values
  // are all distinct so no flatline.
  auto combined = DetectIncidents(
      TraceV({0, 100, 200, 600, 700, 800}, {100, 110, 120, 200, 210, 220}),
      1000, frules);
  CHECK(combined.size() == 1 && combined[0].type == "stall");
  CHECK(combined[0].start_ms == 500 && combined[0].end_ms == 600);

  // Empty trace: no incidents. SHA-256 known-answer ("abc").
  CHECK(DetectIncidents({}, 1000, frules).empty());
  CHECK(Sha256Hex("abc") ==
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
  CHECK(Sha256Hex("") ==
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");

  // Rolling window, hand-checked: values 100,110,120,200,210,220,
  // window 3. Sums per sample: 100,210,330,430,530,630.
  // final_count 3, final_sum 630, checksum 2230.
  auto golden_events =
      TraceV({0, 100, 200, 600, 700, 800}, {100, 110, 120, 200, 210, 220});
  for (auto stats : {ComputeWindowReference(golden_events, 3),
                     ComputeWindowRing(golden_events, 3)}) {
    CHECK(stats.final_count == 3);
    CHECK(stats.final_sum == 630);
    CHECK(stats.checksum == 2230);
  }

  // Parity: deterministic pseudo-random trace (LCG, fixed seed),
  // window sizes covering 1, small, wrap-heavy, and larger than n.
  std::vector<Event> big;
  uint32_t state = 12345;
  for (int i = 0; i < 5000; ++i) {
    state = state * 1664525u + 1013904223u;
    Event e;
    e.session_id = "s"; e.device_id = "d"; e.seq = i;
    e.device_elapsed_ms = i * 100; e.observed_ms = i * 100;
    e.value = static_cast<int64_t>((state >> 16) % 1024);
    big.push_back(e);
  }
  for (int64_t w : {1, 2, 3, 7, 64, 1024, 5000, 8192}) {
    auto ref = ComputeWindowReference(big, w);
    auto ring = ComputeWindowRing(big, w);
    CHECK(ref.final_count == ring.final_count);
    CHECK(ref.final_sum == ring.final_sum);
    CHECK(ref.checksum == ring.checksum);
  }
  // Empty trace: zero stats, no crash, both paths.
  CHECK(ComputeWindowReference({}, 3).checksum == 0);
  CHECK(ComputeWindowRing({}, 3).final_count == 0);

  if (failures == 0) std::cout << "all C++ replay tests passed\n";
  return failures == 0 ? 0 : 1;
}
