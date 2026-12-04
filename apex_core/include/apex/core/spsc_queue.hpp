// Copyright (c) 2026 Gazuua. All rights reserved. Licensed under the MIT License.

#pragma once

#include <apex/core/detail/math_utils.hpp>

#include <boost/asio/async_result.hpp>
#include <boost/asio/awaitable.hpp>
#include <boost/asio/io_context.hpp>
#include <boost/asio/post.hpp>
#include <boost/asio/use_awaitable.hpp>

#include <atomic>
#include <cassert>
#include <cstddef>
#include <functional>
#include <memory>
#include <optional>
#include <span>
#include <stdexcept>
#include <type_traits>
#include <utility>
#include <vector>

namespace apex::core
{

/// Wait-free bounded SPSC (Single-Producer, Single-Consumer) queue.
/// Designed for inter-core communication in SPSC all-to-all mesh.
///
/// - Single producer enqueues (wait-free, no CAS).
/// - Single consumer dequeues (wait-free).
/// - Fixed capacity set at construction time (power-of-2).
/// - Cache-line aligned to prevent false sharing.
/// - Awaitable enqueue() for backpressure (큐 full → coroutine suspend).
///   프로듀서 스레드의 여러 코루틴이 같은 큐에서 동시에 대기할 수 있다.
///
/// Template parameter T must be trivially copyable.
///
/// ## Ordering guarantee
/// Strict FIFO — single producer, single consumer.
///
/// ## Thread safety
/// Exactly one producer thread and one consumer thread.
/// NOT safe for multiple producers or multiple consumers.
template <typename T>
    requires std::is_trivially_copyable_v<T>
class alignas(64) SpscQueue
{
  public:
    /// @param capacity Queue capacity (rounded up to power-of-2).
    /// @param producer_io Producer core's io_context (for await resume).
    explicit SpscQueue(size_t capacity, boost::asio::io_context& producer_io);
    ~SpscQueue();

    SpscQueue(const SpscQueue&) = delete;
    SpscQueue& operator=(const SpscQueue&) = delete;
    SpscQueue(SpscQueue&&) = delete;
    SpscQueue& operator=(SpscQueue&&) = delete;

    // === Producer API (단일 스레드) ===

    /// Non-blocking enqueue. Returns false if queue is full.
    bool try_enqueue(const T& item) noexcept;

    /// Awaitable enqueue. Suspends while the queue is full and retries after every wake.
    /// Must run on producer_io's thread. Waiters are woken in arrival order.
    /// Takes item by value so that it survives in the coroutine frame across suspend points.
    boost::asio::awaitable<void> enqueue(T item);

    // === Consumer API (단일 스레드) ===

    /// Non-blocking dequeue. Returns nullopt if queue is empty.
    [[nodiscard]] std::optional<T> try_dequeue() noexcept;

    /// Batch drain into caller-provided buffer. Returns count drained.
    size_t drain(std::span<T> batch) noexcept;

    /// Call after try_dequeue()/drain() freed space — wakes waiting enqueue() calls.
    void notify_producer_if_waiting() noexcept;

    /// Shutdown — fails every waiting enqueue() with operation_aborted.
    /// Call on the producer thread or after it stopped (waiters are producer-owned).
    void cancel_waiting_producer() noexcept;

    /// Thread-safe approximate count.
    [[nodiscard]] size_t size_approx() const noexcept;

    /// Thread-safe.
    [[nodiscard]] size_t capacity() const noexcept;

    /// Thread-safe approximate check.
    [[nodiscard]] bool empty() const noexcept;

  private:
    struct Slot
    {
        T data;
    };

    using WaitHandler = std::move_only_function<void(boost::system::error_code)>;

    void register_waiter(WaitHandler handler); // producer thread
    void post_wake();                          // any thread
    void wake_waiters();                       // producer thread

    // Producer-only — 클래스 alignas(64)에 의해 캐시라인 선두 정렬.
    alignas(64) size_t head_{0};
    std::vector<WaitHandler> waiters_; // suspended enqueue() calls, in arrival order

    // Consumer-only
    alignas(64) size_t tail_{0};

    // Cross-thread coordination (acquire-release)
    alignas(64) std::atomic<size_t> published_{0}; // producer writes (release), consumer reads (acquire)
    alignas(64) std::atomic<size_t> consumed_{0};  // consumer writes (release), producer reads (acquire)

    // Immutable after construction
    size_t capacity_;
    size_t mask_;
    std::unique_ptr<Slot[]> slots_;

    // Await backpressure
    boost::asio::io_context& producer_io_;
    // waiters_ may be non-empty and no wake is scheduled yet. Separate cache line (cross-thread).
    alignas(64) std::atomic<bool> producer_waiting_{false};
};

// --- Implementation ---

template <typename T>
    requires std::is_trivially_copyable_v<T>
SpscQueue<T>::SpscQueue(size_t capacity, boost::asio::io_context& producer_io)
    : capacity_(detail::next_power_of_2(capacity < 1 ? 1 : capacity))
    , mask_(capacity_ - 1)
    , slots_(std::make_unique<Slot[]>(capacity_))
    , producer_io_(producer_io)
{
    if (capacity_ == 0)
    {
        throw std::overflow_error("SpscQueue capacity overflow in next_power_of_2");
    }
}

template <typename T>
    requires std::is_trivially_copyable_v<T>
SpscQueue<T>::~SpscQueue() = default;

template <typename T>
    requires std::is_trivially_copyable_v<T>
bool SpscQueue<T>::try_enqueue(const T& item) noexcept
{
    auto consumed = consumed_.load(std::memory_order_acquire);
    if (head_ - consumed >= capacity_)
    {
        return false; // full
    }
    slots_[head_ & mask_].data = item;
    ++head_;
    published_.store(head_, std::memory_order_release);
    return true;
}

template <typename T>
    requires std::is_trivially_copyable_v<T>
boost::asio::awaitable<void> SpscQueue<T>::enqueue(T item)
{
    // A wake means space was freed, not that it is still free: another waiter or try_enqueue()
    // (post_to) on this producer thread can take the slot first. Retry until the item fits.
    while (!try_enqueue(item))
    {
        co_await boost::asio::async_initiate<decltype(boost::asio::use_awaitable), void(boost::system::error_code)>(
            [this](auto handler) { register_waiter(WaitHandler{std::move(handler)}); }, boost::asio::use_awaitable);
    }
}

template <typename T>
    requires std::is_trivially_copyable_v<T>
void SpscQueue<T>::register_waiter(WaitHandler handler)
{
    waiters_.push_back(std::move(handler));

    // Dekker handshake with notify_producer_if_waiting(): raise the flag, then re-check for space.
    // The flag store/load and both consumed_ accesses are seq_cst, so either this re-check sees the
    // consumer's consumed_ store or the consumer sees the flag. Checking before raising the flag
    // let a drain + notify slip in between, and nobody woke the producer.
    producer_waiting_.store(true, std::memory_order_seq_cst);
    if (head_ - consumed_.load(std::memory_order_seq_cst) < capacity_)
    {
        // Space appeared meanwhile — wake ourselves unless the consumer already claimed the wake.
        if (producer_waiting_.exchange(false, std::memory_order_acq_rel))
            post_wake();
    }
}

template <typename T>
    requires std::is_trivially_copyable_v<T>
void SpscQueue<T>::post_wake()
{
    boost::asio::post(producer_io_, [this] { wake_waiters(); });
}

template <typename T>
    requires std::is_trivially_copyable_v<T>
void SpscQueue<T>::wake_waiters()
{
    // Each resumed enqueue() retries; one that still finds the queue full registers again.
    auto waiters = std::exchange(waiters_, {});
    for (auto& handler : waiters)
        handler(boost::system::error_code{});
}

template <typename T>
    requires std::is_trivially_copyable_v<T>
std::optional<T> SpscQueue<T>::try_dequeue() noexcept
{
    auto published = published_.load(std::memory_order_acquire);
    if (tail_ >= published)
    {
        return std::nullopt; // empty
    }
    T item = slots_[tail_ & mask_].data;
    ++tail_;
    consumed_.store(tail_, std::memory_order_release);
    return item;
}

template <typename T>
    requires std::is_trivially_copyable_v<T>
size_t SpscQueue<T>::drain(std::span<T> batch) noexcept
{
    auto published = published_.load(std::memory_order_acquire);
    size_t available = published - tail_;
    size_t count = std::min(available, batch.size());

    for (size_t i = 0; i < count; ++i)
    {
        batch[i] = slots_[(tail_ + i) & mask_].data;
    }
    tail_ += count;
    if (count > 0)
    {
        consumed_.store(tail_, std::memory_order_release);
    }
    return count;
}

template <typename T>
    requires std::is_trivially_copyable_v<T>
void SpscQueue<T>::notify_producer_if_waiting() noexcept
{
    // Dekker handshake with register_waiter(): re-publish consumed_ with seq_cst so this store and
    // the flag load below are totally ordered with the producer's flag store and re-check. A release
    // store followed by a load may be reordered (store buffer), letting both sides miss each other.
    consumed_.store(tail_, std::memory_order_seq_cst);
    if (!producer_waiting_.load(std::memory_order_seq_cst))
        return;

    // The producer may reclaim the wake in its re-check; the exchange lets exactly one side post it.
    if (producer_waiting_.exchange(false, std::memory_order_acq_rel))
        post_wake();
}

template <typename T>
    requires std::is_trivially_copyable_v<T>
void SpscQueue<T>::cancel_waiting_producer() noexcept
{
    producer_waiting_.store(false, std::memory_order_relaxed);
    for (auto& handler : std::exchange(waiters_, {}))
    {
        boost::asio::post(producer_io_,
                          [h = std::move(handler)]() mutable { h(boost::asio::error::operation_aborted); });
    }
}

template <typename T>
    requires std::is_trivially_copyable_v<T>
size_t SpscQueue<T>::size_approx() const noexcept
{
    auto pub = published_.load(std::memory_order_relaxed);
    auto con = consumed_.load(std::memory_order_relaxed);
    return (pub >= con) ? (pub - con) : 0;
}

template <typename T>
    requires std::is_trivially_copyable_v<T>
size_t SpscQueue<T>::capacity() const noexcept
{
    return capacity_;
}

template <typename T>
    requires std::is_trivially_copyable_v<T>
bool SpscQueue<T>::empty() const noexcept
{
    return published_.load(std::memory_order_relaxed) == consumed_.load(std::memory_order_relaxed);
}

} // namespace apex::core
