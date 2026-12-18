#include "replay.hpp"

#include <set>
#include <sstream>
#include <stdexcept>

namespace tracerelay {
namespace {

constexpr int64_t kMaxInt = 2147483647LL;
const char* kHeader = "session_id,device_id,seq,device_elapsed_ms,observed_ms,value";

int64_t ParseCanonicalInt(const std::string& field, const std::string& text,
                          int lineno) {
  auto fail = [&]() {
    throw std::runtime_error("line " + std::to_string(lineno) + ": " + field +
                             "='" + text + "' is not a canonical nonnegative integer");
  };
  if (text.empty()) fail();
  if (text.size() > 1 && text[0] == '0') fail();  // no leading zeros
  int64_t value = 0;
  for (char c : text) {
    if (c < '0' || c > '9') fail();
    value = value * 10 + (c - '0');
    if (value > kMaxInt) fail();
  }
  return value;
}

std::vector<std::string> Split(const std::string& line, char delim) {
  std::vector<std::string> parts;
  std::string cur;
  for (char c : line) {
    if (c == delim) {
      parts.push_back(cur);
      cur.clear();
    } else {
      cur.push_back(c);
    }
  }
  parts.push_back(cur);
  return parts;
}

std::string Trim(const std::string& s) {
  size_t b = s.find_first_not_of(" \t");
  if (b == std::string::npos) return "";
  size_t e = s.find_last_not_of(" \t");
  return s.substr(b, e - b + 1);
}

}  // namespace

std::vector<Event> ParseEventsCsv(const std::string& text) {
  if (text.find('\r') != std::string::npos) {
    throw std::runtime_error("events.csv must use LF line endings only");
  }
  std::vector<Event> events;
  std::set<int64_t> seen_seq;
  std::istringstream in(text);
  std::string line;
  int lineno = 0;
  int64_t prev_observed = -1;
  while (std::getline(in, line)) {
    ++lineno;
    if (lineno == 1) {
      if (line != kHeader) {
        throw std::runtime_error(std::string("header must be exactly: ") + kHeader);
      }
      continue;
    }
    if (line.empty()) {
      throw std::runtime_error("line " + std::to_string(lineno) + ": empty row");
    }
    auto f = Split(line, ',');
    if (f.size() != 6) {
      throw std::runtime_error("line " + std::to_string(lineno) +
                               ": expected 6 fields, got " + std::to_string(f.size()));
    }
    Event e;
    e.session_id = f[0];
    e.device_id = f[1];
    e.seq = ParseCanonicalInt("seq", f[2], lineno);
    e.device_elapsed_ms = ParseCanonicalInt("device_elapsed_ms", f[3], lineno);
    e.observed_ms = ParseCanonicalInt("observed_ms", f[4], lineno);
    e.value = ParseCanonicalInt("value", f[5], lineno);
    if (e.value > 1023) {
      throw std::runtime_error("line " + std::to_string(lineno) +
                               ": value out of normalized range [0, 1023]");
    }
    if (!seen_seq.insert(e.seq).second) {
      throw std::runtime_error("line " + std::to_string(lineno) +
                               ": duplicate seq " + std::to_string(e.seq));
    }
    if (prev_observed >= 0 && e.observed_ms < prev_observed) {
      throw std::runtime_error("line " + std::to_string(lineno) + ": observed_ms " +
                               std::to_string(e.observed_ms) + " goes backwards (previous " +
                               std::to_string(prev_observed) + ")");
    }
    prev_observed = e.observed_ms;
    events.push_back(e);
  }
  if (lineno == 0) throw std::runtime_error("empty input: missing header");
  return events;
}

Rules ParseRules(const std::string& text) {
  Rules rules;
  bool seen_stall = false, seen_flatline = false, seen_window = false;
  std::istringstream in(text);
  std::string line;
  int lineno = 0;
  while (std::getline(in, line)) {
    ++lineno;
    line = Trim(line);
    if (line.empty() || line[0] == '#') continue;
    auto pos = line.find('=');
    if (pos == std::string::npos) {
      throw std::runtime_error("rules line " + std::to_string(lineno) + ": expected key=value");
    }
    std::string key = Trim(line.substr(0, pos));
    std::string val = Trim(line.substr(pos + 1));
    int64_t n = ParseCanonicalInt(key, val, lineno);
    if (n < 1) {
      throw std::runtime_error("rules line " + std::to_string(lineno) + ": " + key + " must be >= 1");
    }
    if (key == "stall_ms") {
      rules.stall_ms = n; seen_stall = true;
    } else if (key == "flatline_samples") {
      rules.flatline_samples = n; seen_flatline = true;
    } else if (key == "window_samples") {
      rules.window_samples = n; seen_window = true;
    } else {
      throw std::runtime_error("rules line " + std::to_string(lineno) + ": unknown key '" + key + "'");
    }
  }
  if (!seen_stall || !seen_flatline || !seen_window) {
    throw std::runtime_error("rules must define stall_ms, flatline_samples and window_samples");
  }
  return rules;
}

std::vector<Incident> DetectStalls(const std::vector<Event>& events,
                                   int64_t capture_end_ms, int64_t stall_ms) {
  std::vector<Incident> incidents;
  if (events.empty()) return incidents;  // no_data, not a made-up incident
  int64_t last = events.front().observed_ms;
  for (size_t i = 1; i < events.size(); ++i) {
    int64_t now = events[i].observed_ms;
    int64_t deadline = last + stall_ms;
    if (now > deadline) {
      incidents.push_back({"stall", deadline, now, false});
    }
    last = now;
  }
  int64_t deadline = last + stall_ms;
  if (deadline <= capture_end_ms) {
    incidents.push_back({"stall", deadline, capture_end_ms, true});
  }
  return incidents;
}

std::string ReportJson(const std::vector<Event>& events,
                       const std::vector<Incident>& incidents,
                       int64_t capture_end_ms, const Rules& rules,
                       const std::string& impl) {
  std::ostringstream out;
  out << "{\n";
  out << "  \"schema_version\": 1,\n";
  out << "  \"impl\": \"" << impl << "\",\n";
  out << "  \"status\": \"" << (events.empty() ? "no_data" : "ok") << "\",\n";
  out << "  \"event_count\": " << events.size() << ",\n";
  out << "  \"capture_end_ms\": " << capture_end_ms << ",\n";
  out << "  \"config\": {\"stall_ms\": " << rules.stall_ms
      << ", \"flatline_samples\": " << rules.flatline_samples
      << ", \"window_samples\": " << rules.window_samples << "},\n";
  out << "  \"incidents\": [";
  for (size_t i = 0; i < incidents.size(); ++i) {
    const auto& inc = incidents[i];
    out << (i ? ", " : "") << "{\"type\": \"" << inc.type
        << "\", \"start_ms\": " << inc.start_ms
        << ", \"end_ms\": " << inc.end_ms
        << ", \"open_at_end\": " << (inc.open_at_end ? "true" : "false") << "}";
  }
  out << "]\n}\n";
  return out.str();
}

}  // namespace tracerelay
