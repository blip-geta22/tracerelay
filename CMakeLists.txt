cmake_minimum_required(VERSION 3.16)
project(tracerelay CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()
add_compile_options(-Wall -Wextra)

add_library(replay_core replay/replay.cpp)
target_include_directories(replay_core PUBLIC replay)

add_executable(tracerelay-replay replay/main.cpp)
target_link_libraries(tracerelay-replay PRIVATE replay_core)

enable_testing()
add_executable(test_replay tests/cpp/test_replay.cpp)
target_link_libraries(test_replay PRIVATE replay_core)
add_test(NAME test_replay COMMAND test_replay)

# Golden fixture through the real CLI: stall must be 500-600, closed.
add_test(NAME golden_cli
  COMMAND tracerelay-replay
    --input ${CMAKE_CURRENT_SOURCE_DIR}/fixtures/golden/events.csv
    --end-ms 1000
    --config ${CMAKE_CURRENT_SOURCE_DIR}/fixtures/golden/rules.conf
    --impl reference
    --output ${CMAKE_CURRENT_BINARY_DIR}/golden-report.json)

# Window-update micro-benchmark: isolates O(window) rescan vs O(1)
# ring update from CSV parsing and disk I/O (Day 8).
add_executable(bench_window bench/bench_window.cpp)
target_link_libraries(bench_window PRIVATE replay_core)

# Ring impl must produce the same golden report incidents/window.
add_test(NAME golden_cli_ring
  COMMAND tracerelay-replay
    --input ${CMAKE_CURRENT_SOURCE_DIR}/fixtures/golden/events.csv
    --end-ms 1000
    --config ${CMAKE_CURRENT_SOURCE_DIR}/fixtures/golden/rules.conf
    --impl ring
    --output ${CMAKE_CURRENT_BINARY_DIR}/golden-report-ring.json)
