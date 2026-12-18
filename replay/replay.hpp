#pragma once
// TraceRelay replay core (Day 2): virtual clock + reference stall detector.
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
  int64_t flatline_samples = 4;  // parsed now, detector lands Day 3
  int64_t window_samples = 3;    // parsed now, metrics land Day 6
};

struct Incident {
  std::string type;  // "stall"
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

std::string ReportJson(const std::vector<Event>& events,
                       const std::vector<Incident>& incidents,
                       int64_t capture_end_ms, const Rules& rules,
                       const std::string& impl);

}  // namespace tracerelay
