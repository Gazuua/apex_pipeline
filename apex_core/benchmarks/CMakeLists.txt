# Copyright (c) 2026 Gazuua. All rights reserved. Licensed under the MIT License.

find_package(benchmark CONFIG QUIET)
if(NOT benchmark_FOUND)
    message(STATUS "Google Benchmark not found — benchmarks will not be built")
    return()
endif()

message(STATUS "Building benchmarks")

# Shared bench_main (custom main with SystemProfile)
add_library(apex_bench_main OBJECT bench_main.cpp)
apex_set_warnings(apex_bench_main)
target_include_directories(apex_bench_main PRIVATE ${CMAKE_CURRENT_SOURCE_DIR})
target_link_libraries(apex_bench_main PRIVATE apex::core benchmark::benchmark)

# Output directory: APEX_CORE_BIN_DIR (상위 CMakeLists.txt에서 정의)
set(_bench_bin_dir "${APEX_CORE_BIN_DIR}")

# Helper function — each benchmark is an independent executable
function(apex_add_benchmark BENCH_NAME BENCH_SOURCE)
    add_executable(${BENCH_NAME} ${BENCH_SOURCE} $<TARGET_OBJECTS:apex_bench_main>)
    target_include_directories(${BENCH_NAME} PRIVATE ${CMAKE_CURRENT_SOURCE_DIR})
    target_link_libraries(${BENCH_NAME} PRIVATE apex::core benchmark::benchmark)
    apex_set_warnings(${BENCH_NAME})
    set_target_properties(${BENCH_NAME} PROPERTIES
        RUNTIME_OUTPUT_DIRECTORY "${_bench_bin_dir}")
    if(WIN32)
        add_custom_command(TARGET ${BENCH_NAME} POST_BUILD
            COMMAND "$<$<BOOL:$<TARGET_RUNTIME_DLLS:${BENCH_NAME}>>:${CMAKE_COMMAND}>"
                    "$<$<BOOL:$<TARGET_RUNTIME_DLLS:${BENCH_NAME}>>:-E>"
                    "$<$<BOOL:$<TARGET_RUNTIME_DLLS:${BENCH_NAME}>>:copy_if_different>"
                    $<TARGET_RUNTIME_DLLS:${BENCH_NAME}>
                    "$<$<BOOL:$<TARGET_RUNTIME_DLLS:${BENCH_NAME}>>:$<TARGET_FILE_DIR:${BENCH_NAME}>>"
            COMMAND_EXPAND_LISTS
        )
    endif()
endfunction()

# --- Micro benchmarks ---
apex_add_benchmark(bench_mpsc_queue    micro/bench_mpsc_queue.cpp)
apex_add_benchmark(bench_spsc_queue    micro/bench_spsc_queue.cpp)
apex_add_benchmark(bench_ring_buffer   micro/bench_ring_buffer.cpp)
apex_add_benchmark(bench_frame_codec   micro/bench_frame_codec.cpp)
apex_add_benchmark(bench_dispatcher    micro/bench_dispatcher.cpp)
apex_add_benchmark(bench_timing_wheel  micro/bench_timing_wheel.cpp)
apex_add_benchmark(bench_allocators    micro/bench_allocators.cpp)
apex_add_benchmark(bench_serialization   micro/bench_serialization.cpp)
apex_add_benchmark(bench_session_lifecycle micro/bench_session_lifecycle.cpp)
apex_add_benchmark(bench_intrusive_vs_shared micro/bench_intrusive_vs_shared.cpp)

# --- Integration benchmarks ---
apex_add_benchmark(bench_cross_core_latency       integration/bench_cross_core_latency.cpp)
apex_add_benchmark(bench_frame_pipeline            integration/bench_frame_pipeline.cpp)
apex_add_benchmark(bench_session_throughput         integration/bench_session_throughput.cpp)
apex_add_benchmark(bench_cross_core_message_passing integration/bench_cross_core_message_passing.cpp)
apex_add_benchmark(bench_architecture_comparison     integration/bench_architecture_comparison.cpp)
apex_add_benchmark(bench_scaling_diagnostics         integration/bench_scaling_diagnostics.cpp)
