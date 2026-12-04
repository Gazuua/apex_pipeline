// Copyright (c) 2026 Gazuua. All rights reserved. Licensed under the MIT License.

#include "../bench_affinity_helper.hpp"
#include "../bench_scaling_points.hpp"

#include <benchmark/benchmark.h>
#include <boost/asio/io_context.hpp>
#include <boost/asio/post.hpp>

#include <array>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <latch>
#include <thread>
#include <unordered_map>
#include <vector>

// ---------------------------------------------------------------------------
// Per-core 스케일링 진단
//
// bench_architecture_comparison의 BM_PerCore_Stateful은 세션 맵 준비·해제와 스레드 생성·join을
// 메인 스레드에서 순차로 처리하고 그 시간까지 잰다. 워커가 늘면 이 순차 구간도 길어지므로,
// 확장률이 선형에 못 미칠 때 원인이 하네스인지 아키텍처·하드웨어인지 가리기 어렵다.
//
// 여기서는 같은 워크로드의 병렬 구간만 잰다 (UseManualTime). 세션 맵은 각 워커가 자기 코어에서
// 만들고, 전원이 준비되면 동시에 출발시켜 마지막 워커가 끝날 때까지를 측정한다.
//   1) ParallelPhase: 워커별 io_context + post 50,000건 + run — PerCore_Stateful의 워커 구간과 동일
//   2) ComputeOnly:   asio 없이 세션 조회 + process 직접 호출 — 하드웨어 상한 (클럭·캐시·메모리)
// 두 결과의 차이가 asio post/run과 핸들러 힙 할당 비용이다.
//
// 세션 상태는 캐시 라인에 맞춘다. 워커들이 같은 힙에서 동시에 맵을 만들면 서로 다른 워커의 노드가
// 캐시 라인을 나눠 써서, 쓰기마다 라인이 코어(CCD) 사이를 오간다. 실서버는 코어별 할당기로 피한다.
// ---------------------------------------------------------------------------

namespace
{

constexpr int SESSIONS_PER_CORE = 1000;
constexpr int MSGS_PER_CORE = 50000;
// ComputeOnly는 1회가 짧아 출발 신호 지연이나 코어 하나의 선점이 결과를 흔들므로, 같은 일을 반복해 측정 구간을 ~10ms로
// 늘린다
constexpr int COMPUTE_ROUNDS = 40;

struct alignas(64) SessionState
{
    uint64_t msg_count{0};
    uint64_t bytes_processed{0};
    uint64_t last_activity{0};
    std::array<uint64_t, 4> context{};

    void process(uint64_t payload)
    {
        ++msg_count;
        bytes_processed += payload & 0xFF;
        last_activity = payload;
        context[0] ^= payload;
        context[1] += context[0] >> 3;
        context[2] ^= context[1] << 5;
        context[3] += context[2];
    }
};

using SessionMap = std::unordered_map<uint64_t, SessionState>;

/// 워커 N개를 띄워 병렬 구간만 측정한다. work(SessionMap&)가 워커 하나의 일이다.
template <typename Work> void run_parallel_phase(benchmark::State& state, int msgs_per_core, Work work)
{
    const auto num_cores = static_cast<int>(state.range(0));

    for (auto _ : state)
    {
        std::vector<SessionMap> sessions(static_cast<std::size_t>(num_cores));
        std::latch ready(num_cores);
        std::latch start(1);
        std::latch done(num_cores);

        std::vector<std::jthread> threads;
        threads.reserve(static_cast<std::size_t>(num_cores));
        for (int c = 0; c < num_cores; ++c)
        {
            threads.emplace_back([&sessions, &ready, &start, &done, &work, c] {
                apex::bench::apply_worker_affinity(c);
                auto& map = sessions[static_cast<std::size_t>(c)];
                for (int s = 0; s < SESSIONS_PER_CORE; ++s)
                    map[static_cast<uint64_t>(s)];
                ready.count_down();
                start.wait();
                work(map);
                done.count_down();
            });
        }

        ready.wait();
        const auto t0 = std::chrono::steady_clock::now();
        start.count_down();
        done.wait();
        const auto t1 = std::chrono::steady_clock::now();

        for (auto& t : threads)
            t.join();

        uint64_t total = 0;
        for (const auto& map : sessions)
            for (const auto& kv : map)
                total += kv.second.msg_count;
        benchmark::DoNotOptimize(total);

        state.SetIterationTime(std::chrono::duration<double>(t1 - t0).count());
    }
    state.SetItemsProcessed(state.iterations() * num_cores * msgs_per_core);
}

} // namespace

static void BM_Diag_PerCore_ParallelPhase(benchmark::State& state)
{
    run_parallel_phase(state, MSGS_PER_CORE, [](SessionMap& map) {
        boost::asio::io_context ctx;
        for (int i = 0; i < MSGS_PER_CORE; ++i)
        {
            auto sid = static_cast<uint64_t>(i % SESSIONS_PER_CORE);
            auto payload = static_cast<uint64_t>(i);
            boost::asio::post(ctx, [&map, sid, payload]() { map[sid].process(payload); });
        }
        ctx.run();
    });
}
BENCHMARK(BM_Diag_PerCore_ParallelPhase)->Apply(apex::bench::apply_scaling_points)->UseManualTime();

static void BM_Diag_PerCore_ComputeOnly(benchmark::State& state)
{
    run_parallel_phase(state, MSGS_PER_CORE * COMPUTE_ROUNDS, [](SessionMap& map) {
        for (int r = 0; r < COMPUTE_ROUNDS; ++r)
        {
            for (int i = 0; i < MSGS_PER_CORE; ++i)
            {
                auto sid = static_cast<uint64_t>(i % SESSIONS_PER_CORE);
                map[sid].process(static_cast<uint64_t>(i));
            }
        }
    });
}
BENCHMARK(BM_Diag_PerCore_ComputeOnly)->Apply(apex::bench::apply_scaling_points)->UseManualTime();
