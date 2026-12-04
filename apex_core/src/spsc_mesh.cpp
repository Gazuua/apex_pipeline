// Copyright (c) 2026 Gazuua. All rights reserved. Licensed under the MIT License.

#include <apex/core/cross_core_dispatcher.hpp>
#include <apex/core/cross_core_op.hpp>
#include <apex/core/spsc_mesh.hpp>

#include <cassert>

namespace apex::core
{

SpscMesh::SpscMesh(uint32_t num_cores, size_t queue_capacity,
                   const std::vector<boost::asio::io_context*>& core_io_contexts)
    : num_cores_(num_cores)
    , drain_rotate_(num_cores, 0)
{
    assert(core_io_contexts.size() == num_cores);
    queues_.resize(static_cast<size_t>(num_cores) * num_cores);
    for (uint32_t src = 0; src < num_cores; ++src)
    {
        for (uint32_t dst = 0; dst < num_cores; ++dst)
        {
            if (src == dst)
                continue;
            queues_[static_cast<size_t>(src) * num_cores + dst] =
                std::make_unique<SpscQueue<CoreMessage>>(queue_capacity, *core_io_contexts[src]);
        }
    }
}

SpscMesh::~SpscMesh() = default;

SpscQueue<CoreMessage>& SpscMesh::queue(uint32_t src, uint32_t dst)
{
    assert(src < num_cores_ && dst < num_cores_ && "queue index out of range");
    assert(src != dst && "cannot send to self via SPSC mesh");
    auto& q = queues_[static_cast<size_t>(src) * num_cores_ + dst];
    assert(q && "queue must exist for src != dst");
    return *q;
}

size_t SpscMesh::drain_all_for(uint32_t dst_core, const std::function<void(uint32_t, const CoreMessage&)>& dispatch,
                               size_t batch_limit)
{
    size_t total = 0;

    // Rotate start index to prevent starvation of higher-numbered sources
    const uint32_t start = drain_rotate_[dst_core];

    for (uint32_t offset = 0; offset < num_cores_; ++offset)
    {
        uint32_t src = (start + offset) % num_cores_;
        if (src == dst_core)
            continue;
        if (total >= batch_limit)
            break;

        auto& q = queue(src, dst_core);
        size_t drained = 0;
        while (total < batch_limit)
        {
            auto msg = q.try_dequeue();
            if (!msg)
                break;

            // ALL messages dispatched through the single callback (dedup)
            if (dispatch)
            {
                dispatch(dst_core, *msg);
            }
            ++total;
            ++drained;
        }

        // Wake a producer waiting on this queue. Only a pass that freed slots needs to:
        // a producer waits on a full queue, and the pass that drains it notifies.
        if (drained > 0)
            q.notify_producer_if_waiting();
    }

    // Advance rotating start for next drain cycle
    drain_rotate_[dst_core] = (start + 1) % num_cores_;

    if (total > 0)
        logger_.trace("SPSC drain consumed {} messages for core={}", total, dst_core);

    return total;
}

size_t SpscMesh::drain_all_for(uint32_t dst_core, const CrossCoreDispatcher& dispatcher,
                               const std::function<void(uint32_t, const CoreMessage&)>& legacy_handler,
                               size_t batch_limit)
{
    // Build unified dispatch that handles LegacyCrossCoreFn inline, then dispatcher, then legacy_handler
    auto unified = [&](uint32_t core_id, const CoreMessage& msg) {
        if (msg.op == CrossCoreOp::LegacyCrossCoreFn)
        {
            auto* task = reinterpret_cast<std::function<void()>*>(msg.data);
            if (task)
            {
                try
                {
                    (*task)();
                }
                catch (const std::exception& e)
                {
                    logger_.error("cross-core task exception core={}: {}", core_id, e.what());
                }
                catch (...)
                {
                    logger_.error("cross-core task unknown exception core={}", core_id);
                }
                delete task;
            }
        }
        else if (dispatcher.has_handler(msg.op))
        {
            dispatcher.dispatch(core_id, msg.source_core, msg.op, reinterpret_cast<void*>(msg.data));
        }
        else if (legacy_handler)
        {
            legacy_handler(core_id, msg);
        }
    };
    return drain_all_for(dst_core, std::function<void(uint32_t, const CoreMessage&)>{unified}, batch_limit);
}

void SpscMesh::shutdown()
{
    for (uint32_t src = 0; src < num_cores_; ++src)
    {
        for (uint32_t dst = 0; dst < num_cores_; ++dst)
        {
            if (src == dst)
                continue;
            auto& q = queue(src, dst);

            q.cancel_waiting_producer();

            // Drain remaining — clean up LegacyCrossCoreFn heap pointers
            while (auto msg = q.try_dequeue())
            {
                if (msg->op == CrossCoreOp::LegacyCrossCoreFn)
                {
                    auto* task = reinterpret_cast<std::function<void()>*>(msg->data);
                    delete task;
                }
            }
        }
    }
}

} // namespace apex::core
