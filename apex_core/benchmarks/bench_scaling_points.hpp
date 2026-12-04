// Copyright (c) 2026 Gazuua. All rights reserved. Licensed under the MIT License.

#pragma once

#include "system_profile.hpp"

#include <benchmark/benchmark.h>

#include <set>

namespace apex::bench
{

/// 스케일링 벤치마크 공통 워커 수 스윕.
///   - {1,2,3,4,8,16}: 모든 하드웨어 공통 포인트 (머신 간 비교 기준)
///   - {6,12,24,32}: 논리 코어 수 이내에서 곡선 해상도 보강
///   - 물리 코어 수 / 논리 코어 수: 전 코어 포화 지점, SMT 포화 지점
inline void apply_scaling_points(benchmark::internal::Benchmark* b)
{
    const auto profile = detect_system_profile();
    const auto physical = static_cast<int>(profile.physical_cores);
    const auto logical = static_cast<int>(profile.logical_cores);

    std::set<int> points{1, 2, 3, 4, 8, 16};
    for (int n : {6, 12, 24, 32})
    {
        if (n <= logical)
            points.insert(n);
    }
    if (physical > 0)
        points.insert(physical);
    if (logical > 0)
        points.insert(logical);

    for (int n : points)
        b->Arg(n);
}

} // namespace apex::bench
