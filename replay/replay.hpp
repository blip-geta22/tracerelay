#pragma once
// TraceRelay replay core (Day 2-3): virtual clock, reference stall
// and flatline detectors.
// The detector iterates recorded arrival order and never sleeps; replay
// time comes from observed_ms in the trace, not from the wall clock.
#include <cstdint>
#include <string>
#include <vector>

namespace tracerelay {

struct Event {
  std::string session_id;
  std::string device_id;
  int64_t seq = 0;
  int64_t device_elapsed_ms = 0;
  int64_t observed_ms = 0;
  int64_t value = 0;
};

struct Rules {
  int64_t stall_ms = 300;
  int64_t flatline_samples = 4;
  int64_t window_samples = 3;    // parsed now, metrics land Day 6
};

struct Incident {
  std::string type;  // "stall" or "flatline"
  int64_t start_ms = 0;
  int64_t end_ms = 0;
  bool open_at_end = false;
};

// Throws std::runtime_error with a line-numbered message on bad input.
std::vector<Event> ParseEventsCsv(const std::string& text);
Rules ParseRules(const std::string& text);

// Reference stall detector.
// - No stall is inferred before the first sample.
// - Deadline after a sample = last observed_ms + stall_ms.
// - A sample arriving exactly on the deadline is on time.
// - A later sample crossing the deadline closes a stall that opened
//   at the deadline (not at the late sample).
// - If the deadline is reached by capture end with no further
//   sample, the stall is open_at_end, ending at capture_end_ms.
std::vector<Incident> DetectStalls(const std::vector<Event>& events,
                                   int64_t capture_end_ms,
                                   int64_t stall_ms);

// Combined reference detector (stall + flatline), incidents sorted
// by start_ms then type. Flatline semantics:
// - Opens on arrival of the flatline_samples-th consecutive
//   identical value; start_ms is that sample's observed_ms.
// - Closes at the first sample with a different value, or is
//   open_at_end at capture end if the run never breaks.
// - A stall ends any open flatline at the stall onset and resets
//   the run, so the sample after a gap starts a fresh run even if
//   its value matches the pre-gap value.
std::vector<Incident> DetectIncidents(const std::vector<Event>& events,
                                      int64_t capture_end_ms,
                                      const Rules& rules);

// Lowercase hex SHA-256 of the exact input bytes, so a report can
// be tied to the trace it replayed (compare checks it).
std::string Sha256Hex(const std::string& bytes);

std::string ReportJson(const std::vector<Event>& events,
                       const std::vector<Incident>& incidents,
                       int64_t capture_end_ms, const Rules& rules,
                       const std::string& impl,
                       const std::string& trace_sha256 = "");

}  // namespace tracerelay
