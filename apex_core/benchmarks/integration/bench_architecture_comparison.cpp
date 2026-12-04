// Copyright (c) 2026 Gazuua. All rights reserved. Licensed under the MIT License.

#include "../bench_affinity_helper.hpp"
#include "../bench_scaling_points.hpp"

#include <benchmark/benchmark.h>
#include <boost/asio/io_context.hpp>
#include <boost/asio/post.hpp>
#include <boost/unordered/concurrent_flat_map.hpp>

#include <array>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <latch>
#include <memory>
#include <mutex>
#include <optional>
#include <thread>
#include <unordered_map>
#include <vector>

// ---------------------------------------------------------------------------
// Architecture comparison — Stateful Message Processing
//
// Simulates realistic server workload: each handler looks up a session,
// reads state, computes, and writes back.
//
//   A) Per-core: each core owns its sessions — zero contention, linear scaling
//   B) Shared (sharded): one io_context, sharded session map with per-shard mutex
//      — the industry-standard optimization for shared-state servers
//   C) Shared (concurrent_flat_map)
//
// Sharded mutex is a fair comparison: it's what a skilled engineer would
// build if they chose the traditional thread pool model.
//
// A~C post one message per handler. D~G (Batched, bottom of file) post many
// messages per handler and time only the parallel phase — see there.
// ---------------------------------------------------------------------------

static constexpr int SESSIONS_PER_CORE = 1000;
static constexpr int MSGS_PER_CORE = 50000;

struct SessionState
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

// Sharded session map — reduces contention by distributing locks
static constexpr int NUM_SHARDS = 64;

struct alignas(64) SessionShard
{
    std::unordered_map<uint64_t, SessionState> sessions;
    std::mutex mtx;
};

// A) Per-core: each core owns its sessions, post + run in same thread
static void BM_PerCore_Stateful(benchmark::State& state)
{
    const auto num_cores = static_cast<int>(state.range(0));
    const int total_msgs = num_cores * MSGS_PER_CORE;

    for (auto _ : state)
    {
        std::vector<std::unordered_map<uint64_t, SessionState>> per_core_sessions(num_cores);
        for (int c = 0; c < num_cores; ++c)
            for (int s = 0; s < SESSIONS_PER_CORE; ++s)
                per_core_sessions[c][static_cast<uint64_t>(s)];

        auto worker = [&per_core_sessions](int c) {
            apex::bench::apply_worker_affinity(c);
            boost::asio::io_context ctx;
            for (int i = 0; i < MSGS_PER_CORE; ++i)
            {
                auto sid = static_cast<uint64_t>(i % SESSIONS_PER_CORE);
                auto payload = static_cast<uint64_t>(i);
                boost::asio::post(
                    ctx, [&per_core_sessions, c, sid, payload]() { per_core_sessions[c][sid].process(payload); });
            }
            ctx.run();
        };

        std::vector<std::jthread> threads;
        threads.reserve(num_cores - 1);
        for (int c = 0; c < num_cores - 1; ++c)
            threads.emplace_back(worker, c);
        worker(num_cores - 1);
        for (auto& t : threads)
            t.join();

        uint64_t total = 0;
        for (int c = 0; c < num_cores; ++c)
            for (auto& kv : per_core_sessions[c])
                total += kv.second.msg_count;
        benchmark::DoNotOptimize(total);
    }
    state.SetItemsProcessed(state.iterations() * total_msgs);
}
BENCHMARK(BM_PerCore_Stateful)->Apply(apex::bench::apply_scaling_points)->UseRealTime();

// B) Shared (sharded): one io_context, sharded session map
//    — per-shard mutex reduces contention vs single global mutex
static void BM_Shared_Stateful(benchmark::State& state)
{
    const auto num_threads = static_cast<int>(state.range(0));
    const int total_msgs = num_threads * MSGS_PER_CORE;
    const int total_sessions = SESSIONS_PER_CORE * num_threads;

    for (auto _ : state)
    {
        boost::asio::io_context ctx;

        // Sharded session map — each shard has its own mutex
        std::array<SessionShard, NUM_SHARDS> shards;
        for (int s = 0; s < total_sessions; ++s)
            shards[s % NUM_SHARDS].sessions[static_cast<uint64_t>(s)];

        // Pre-post all messages
        for (int i = 0; i < total_msgs; ++i)
        {
            auto sid = static_cast<uint64_t>(i % total_sessions);
            auto payload = static_cast<uint64_t>(i);
            auto shard_idx = sid % NUM_SHARDS;
            boost::asio::post(ctx, [&shards, shard_idx, sid, payload]() {
                // Lock only the relevant shard — other shards are accessible concurrently
                std::lock_guard lock(shards[shard_idx].mtx);
                shards[shard_idx].sessions[sid].process(payload);
            });
        }

        // N-1 worker threads + benchmark thread
        std::vector<std::jthread> threads;
        threads.reserve(num_threads - 1);
        for (int t = 0; t < num_threads - 1; ++t)
            threads.emplace_back([&ctx, t]() {
                apex::bench::apply_worker_affinity(t);
                ctx.run();
            });
        apex::bench::apply_worker_affinity(num_threads - 1);
        ctx.run();
        for (auto& t : threads)
            t.join();

        uint64_t total = 0;
        for (auto& shard : shards)
            for (auto& kv : shard.sessions)
                total += kv.second.msg_count;
        benchmark::DoNotOptimize(total);
    }
    state.SetItemsProcessed(state.iterations() * total_msgs);
}
BENCHMARK(BM_Shared_Stateful)->Apply(apex::bench::apply_scaling_points)->UseRealTime();

// C) Shared (concurrent_flat_map): one io_context, boost::concurrent_flat_map
//    — internally sharded with fine-grained locking, no external mutex needed
static void BM_Shared_LockFree_Stateful(benchmark::State& state)
{
    const auto num_threads = static_cast<int>(state.range(0));
    const int total_msgs = num_threads * MSGS_PER_CORE;
    const int total_sessions = SESSIONS_PER_CORE * num_threads;

    for (auto _ : state)
    {
        boost::asio::io_context ctx;

        // Lock-free concurrent session map — no external synchronization needed
        boost::concurrent_flat_map<uint64_t, SessionState> sessions;
        for (int s = 0; s < total_sessions; ++s)
            sessions.emplace(static_cast<uint64_t>(s), SessionState{});

        // Pre-post all messages
        for (int i = 0; i < total_msgs; ++i)
        {
            auto sid = static_cast<uint64_t>(i % total_sessions);
            auto payload = static_cast<uint64_t>(i);
            boost::asio::post(ctx, [&sessions, sid, payload]() {
                // In-place visitation — no operator[], lock-free internally
                sessions.visit(sid, [payload](auto& pair) { pair.second.process(payload); });
            });
        }

        // N-1 worker threads + benchmark thread
        std::vector<std::jthread> threads;
        threads.reserve(num_threads - 1);
        for (int t = 0; t < num_threads - 1; ++t)
            threads.emplace_back([&ctx, t]() {
                apex::bench::apply_worker_affinity(t);
                ctx.run();
            });
        apex::bench::apply_worker_affinity(num_threads - 1);
        ctx.run();
        for (auto& t : threads)
            t.join();

        uint64_t total = 0;
        sessions.cvisit_all([&total](const auto& pair) { total += pair.second.msg_count; });
        benchmark::DoNotOptimize(total);
    }
    state.SetItemsProcessed(state.iterations() * total_msgs);
}
BENCHMARK(BM_Shared_LockFree_Stateful)->Apply(apex::bench::apply_scaling_points)->UseRealTime();

// ---------------------------------------------------------------------------
// Batched workload — parallel phase only
//
// A~C post every message on its own. On Windows the io_context runs on IOCP, so each post and
// each handler run costs a kernel call (PostQueuedCompletionStatus / GetQueuedCompletionStatus)
// plus a handler heap allocation, and that dominates the per-message cost. A~C therefore measure
// how the event-loop path scales more than how the architectures do. A real server handles many
// messages per completion (one SpscMesh drain, one socket read).
//
// D~F carry BATCH messages per post, the CoreEngine drain limit. Workers finish their setup
// (session map, posts), start together, and only the time until the last one finishes is measured
// (UseManualTime). Message-to-session mapping is the same as A~C. G is D with 64 messages per post,
// to show how much the batch size matters.
//
// Session state is cache-line aligned here. Workers build their maps at the same time from the
// shared heap, so without it nodes of different workers share cache lines and every write bounces
// them across cores (and CCDs). A per-core server gets the same isolation from per-core allocators.
// ---------------------------------------------------------------------------

static constexpr int BATCH = 1024; // CoreEngineConfig::drain_batch_limit default
// Keep the timed phase at tens of ms: shorter runs let start-signal latency or one preempted core
// swing the result. Divisible by every batch size used below.
static constexpr int BATCHED_MSGS_PER_CORE = 1 << 21;

struct alignas(64) AlignedSessionState : SessionState
{};

struct alignas(64) AlignedSessionShard
{
    std::unordered_map<uint64_t, AlignedSessionState> sessions;
    std::mutex mtx;
};

namespace
{

/// Runs prepare(c) on `workers` threads, starts them together, and returns the seconds until every
/// run(c) has returned.
template <typename Prepare, typename Run> double measure_parallel(int workers, Prepare prepare, Run run)
{
    std::latch ready(workers);
    std::latch start(1);
    std::latch done(workers);
    std::vector<std::jthread> threads;
    threads.reserve(static_cast<std::size_t>(workers));
    for (int c = 0; c < workers; ++c)
    {
        threads.emplace_back([&, c] {
            apex::bench::apply_worker_affinity(c);
            prepare(c);
            ready.count_down();
            start.wait();
            run(c);
            done.count_down();
        });
    }
    ready.wait();
    const auto t0 = std::chrono::steady_clock::now();
    start.count_down();
    done.wait();
    const auto t1 = std::chrono::steady_clock::now();
    return std::chrono::duration<double>(t1 - t0).count();
}

} // namespace

// D) / G) Per-core, batched: each worker owns its io_context (concurrency_hint 1, as CoreEngine) and sessions
template <int Batch> static void run_percore_batched(benchmark::State& state)
{
    static_assert(BATCHED_MSGS_PER_CORE % Batch == 0);
    const auto num_cores = static_cast<int>(state.range(0));

    struct alignas(64) Core
    {
        std::unordered_map<uint64_t, AlignedSessionState> sessions;
        std::optional<boost::asio::io_context> ctx;
    };

    for (auto _ : state)
    {
        auto cores = std::make_unique<Core[]>(static_cast<std::size_t>(num_cores));
        const double secs = measure_parallel(
            num_cores,
            [&cores](int c) {
                auto& core = cores[static_cast<std::size_t>(c)];
                for (int s = 0; s < SESSIONS_PER_CORE; ++s)
                    core.sessions[static_cast<uint64_t>(s)];
                auto& ctx = core.ctx.emplace(1);
                for (int first = 0; first < BATCHED_MSGS_PER_CORE; first += Batch)
                {
                    boost::asio::post(ctx, [&sessions = core.sessions, first] {
                        for (int i = first; i < first + Batch; ++i)
                            sessions[static_cast<uint64_t>(i % SESSIONS_PER_CORE)].process(static_cast<uint64_t>(i));
                    });
                }
            },
            [&cores](int c) { cores[static_cast<std::size_t>(c)].ctx->run(); });
        state.SetIterationTime(secs);

        uint64_t total = 0;
        for (int c = 0; c < num_cores; ++c)
            for (const auto& kv : cores[static_cast<std::size_t>(c)].sessions)
                total += kv.second.msg_count;
        benchmark::DoNotOptimize(total);
    }
    state.SetItemsProcessed(state.iterations() * num_cores * BATCHED_MSGS_PER_CORE);
}

static void BM_PerCore_Batched(benchmark::State& state)
{
    run_percore_batched<BATCH>(state);
}
BENCHMARK(BM_PerCore_Batched)->Apply(apex::bench::apply_scaling_points)->UseManualTime();

// E) Shared (sharded), batched: one io_context run by every worker, per-shard mutex per message
static void BM_Shared_Batched(benchmark::State& state)
{
    const auto num_threads = static_cast<int>(state.range(0));
    const int total_sessions = SESSIONS_PER_CORE * num_threads;
    const int total_msgs = BATCHED_MSGS_PER_CORE * num_threads;

    for (auto _ : state)
    {
        boost::asio::io_context ctx;
        std::array<AlignedSessionShard, NUM_SHARDS> shards;
        for (int s = 0; s < total_sessions; ++s)
            shards[static_cast<std::size_t>(s % NUM_SHARDS)].sessions[static_cast<uint64_t>(s)];
        for (int first = 0; first < total_msgs; first += BATCH)
        {
            boost::asio::post(ctx, [&shards, first, total_sessions] {
                for (int i = first; i < first + BATCH; ++i)
                {
                    const auto sid = static_cast<uint64_t>(i % total_sessions);
                    auto& shard = shards[sid % NUM_SHARDS];
                    std::lock_guard lock(shard.mtx);
                    shard.sessions[sid].process(static_cast<uint64_t>(i));
                }
            });
        }
        state.SetIterationTime(measure_parallel(num_threads, [](int) {}, [&ctx](int) { ctx.run(); }));

        uint64_t total = 0;
        for (auto& shard : shards)
            for (auto& kv : shard.sessions)
                total += kv.second.msg_count;
        benchmark::DoNotOptimize(total);
    }
    state.SetItemsProcessed(state.iterations() * num_threads * BATCHED_MSGS_PER_CORE);
}
BENCHMARK(BM_Shared_Batched)->Apply(apex::bench::apply_scaling_points)->UseManualTime();

// F) Shared (concurrent_flat_map), batched
static void BM_Shared_LockFree_Batched(benchmark::State& state)
{
    const auto num_threads = static_cast<int>(state.range(0));
    const int total_sessions = SESSIONS_PER_CORE * num_threads;
    const int total_msgs = BATCHED_MSGS_PER_CORE * num_threads;

    for (auto _ : state)
    {
        boost::asio::io_context ctx;
        boost::concurrent_flat_map<uint64_t, AlignedSessionState> sessions;
        for (int s = 0; s < total_sessions; ++s)
            sessions.emplace(static_cast<uint64_t>(s), AlignedSessionState{});
        for (int first = 0; first < total_msgs; first += BATCH)
        {
            boost::asio::post(ctx, [&sessions, first, total_sessions] {
                for (int i = first; i < first + BATCH; ++i)
                {
                    const auto payload = static_cast<uint64_t>(i);
                    sessions.visit(static_cast<uint64_t>(i % total_sessions),
                                   [payload](auto& pair) { pair.second.process(payload); });
                }
            });
        }
        state.SetIterationTime(measure_parallel(num_threads, [](int) {}, [&ctx](int) { ctx.run(); }));

        uint64_t total = 0;
        sessions.cvisit_all([&total](const auto& pair) { total += pair.second.msg_count; });
        benchmark::DoNotOptimize(total);
    }
    state.SetItemsProcessed(state.iterations() * num_threads * BATCHED_MSGS_PER_CORE);
}
BENCHMARK(BM_Shared_LockFree_Batched)->Apply(apex::bench::apply_scaling_points)->UseManualTime();

// G) D with 64 messages per post
static void BM_PerCore_Batched64(benchmark::State& state)
{
    run_percore_batched<64>(state);
}
BENCHMARK(BM_PerCore_Batched64)->Apply(apex::bench::apply_scaling_points)->UseManualTime();
