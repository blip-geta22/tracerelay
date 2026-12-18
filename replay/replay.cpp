#include "replay.hpp"

#include <algorithm>
#include <array>
#include <cstring>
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

std::vector<Incident> DetectIncidents(const std::vector<Event>& events,
                                      int64_t capture_end_ms,
                                      const Rules& rules) {
  std::vector<Incident> incidents;
  if (events.empty()) return incidents;  // no_data, not a made-up incident

  int64_t last_observed = events.front().observed_ms;
  int64_t run_value = events.front().value;
  int64_t run_length = 1;
  bool flatline_open = false;
  int64_t flatline_start = 0;
  if (run_length >= rules.flatline_samples) {
    flatline_open = true;
    flatline_start = last_observed;
  }

  auto close_flatline = [&](int64_t end_ms, bool open_at_end) {
    if (flatline_open) {
      incidents.push_back({"flatline", flatline_start, end_ms, open_at_end});
      flatline_open = false;
    }
  };

  for (size_t i = 1; i < events.size(); ++i) {
    const Event& e = events[i];
    int64_t deadline = last_observed + rules.stall_ms;
    if (e.observed_ms > deadline) {
      // Stall: ends any open flatline at the stall onset and
      // resets the run. This sample starts a fresh run.
      close_flatline(deadline, false);
      incidents.push_back({"stall", deadline, e.observed_ms, false});
      run_value = e.value;
      run_length = 1;
    } else if (e.value == run_value) {
      ++run_length;
    } else {
      close_flatline(e.observed_ms, false);
      run_value = e.value;
      run_length = 1;
    }
    if (!flatline_open && run_length >= rules.flatline_samples) {
      flatline_open = true;
      flatline_start = e.observed_ms;
    }
    last_observed = e.observed_ms;
  }

  int64_t deadline = last_observed + rules.stall_ms;
  if (deadline <= capture_end_ms) {
    // Open tail stall; it also ends any open flatline at its onset.
    close_flatline(deadline, false);
    incidents.push_back({"stall", deadline, capture_end_ms, true});
  } else {
    close_flatline(capture_end_ms, true);
  }

  std::sort(incidents.begin(), incidents.end(),
            [](const Incident& a, const Incident& b) {
              if (a.start_ms != b.start_ms) return a.start_ms < b.start_ms;
              return a.type < b.type;
            });
  return incidents;
}

WindowStats ComputeWindowReference(const std::vector<Event>& events,
                                   int64_t window_samples) {
  WindowStats stats;
  stats.window_samples = window_samples;
  for (size_t i = 0; i < events.size(); ++i) {
    size_t begin = (i + 1 > static_cast<size_t>(window_samples))
                       ? i + 1 - static_cast<size_t>(window_samples)
                       : 0;
    int64_t sum = 0;
    for (size_t j = begin; j <= i; ++j) sum += events[j].value;
    stats.final_count = static_cast<int64_t>(i + 1 - begin);
    stats.final_sum = sum;
    stats.checksum += sum;
  }
  return stats;
}

WindowStats ComputeWindowRing(const std::vector<Event>& events,
                              int64_t window_samples) {
  WindowStats stats;
  stats.window_samples = window_samples;
  // Fixed-size ring: slot head % window holds the oldest value once
  // full, so eviction is one subtraction, never a rescan.
  std::vector<int64_t> ring(static_cast<size_t>(window_samples), 0);
  int64_t sum = 0;
  int64_t count = 0;
  for (size_t i = 0; i < events.size(); ++i) {
    size_t slot = i % static_cast<size_t>(window_samples);
    if (count == window_samples) sum -= ring[slot];  // evict oldest
    ring[slot] = events[i].value;
    sum += events[i].value;
    if (count < window_samples) ++count;
    stats.final_count = count;
    stats.final_sum = sum;
    stats.checksum += sum;
  }
  return stats;
}

std::string Sha256Hex(const std::string& bytes) {
  // Standard SHA-256 (FIPS 180-4), implemented here so the replay
  // binary needs no crypto library dependency.
  static const uint32_t k[64] = {
      0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1,
      0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3,
      0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,
      0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
      0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147,
      0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,
      0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
      0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
      0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a,
      0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
      0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};
  uint32_t h[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
                   0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
  auto rotr = [](uint32_t x, int n) { return (x >> n) | (x << (32 - n)); };

  std::string msg = bytes;
  uint64_t bit_len = static_cast<uint64_t>(bytes.size()) * 8;
  msg.push_back(static_cast<char>(0x80));
  while (msg.size() % 64 != 56) msg.push_back('\0');
  for (int i = 7; i >= 0; --i) {
    msg.push_back(static_cast<char>((bit_len >> (i * 8)) & 0xff));
  }

  for (size_t chunk = 0; chunk < msg.size(); chunk += 64) {
    uint32_t w[64];
    for (int i = 0; i < 16; ++i) {
      const auto* p = reinterpret_cast<const unsigned char*>(&msg[chunk + i * 4]);
      w[i] = (uint32_t(p[0]) << 24) | (uint32_t(p[1]) << 16) |
             (uint32_t(p[2]) << 8) | uint32_t(p[3]);
    }
    for (int i = 16; i < 64; ++i) {
      uint32_t s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >> 3);
      uint32_t s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >> 10);
      w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    uint32_t a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5],
             g = h[6], hh = h[7];
    for (int i = 0; i < 64; ++i) {
      uint32_t s1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
      uint32_t ch = (e & f) ^ (~e & g);
      uint32_t t1 = hh + s1 + ch + k[i] + w[i];
      uint32_t s0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
      uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
      uint32_t t2 = s0 + maj;
      hh = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
    }
    h[0] += a; h[1] += b; h[2] += c; h[3] += d;
    h[4] += e; h[5] += f; h[6] += g; h[7] += hh;
  }

  static const char* hex = "0123456789abcdef";
  std::string out;
  for (uint32_t word : h) {
    for (int i = 7; i >= 0; --i) out.push_back(hex[(word >> (i * 4)) & 0xf]);
  }
  return out;
}

std::string ReportJson(const std::vector<Event>& events,
                       const std::vector<Incident>& incidents,
                       int64_t capture_end_ms, const Rules& rules,
                       const std::string& impl,
                       const std::string& trace_sha256,
                       const WindowStats* window) {
  std::ostringstream out;
  out << "{\n";
  out << "  \"schema_version\": 1,\n";
  out << "  \"impl\": \"" << impl << "\",\n";
  out << "  \"status\": \"" << (events.empty() ? "no_data" : "ok") << "\",\n";
  out << "  \"event_count\": " << events.size() << ",\n";
  if (!trace_sha256.empty()) {
    out << "  \"trace_sha256\": \"" << trace_sha256 << "\",\n";
  }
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
  out << "]";
  if (window != nullptr) {
    out << ",\n  \"window\": {\"window_samples\": " << window->window_samples
        << ", \"final_count\": " << window->final_count
        << ", \"final_sum\": " << window->final_sum
        << ", \"checksum\": " << window->checksum << "}";
  }
  out << "\n}\n";
  return out.str();
}

}  // namespace tracerelay
