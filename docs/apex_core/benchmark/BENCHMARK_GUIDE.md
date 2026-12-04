# 벤치마크 실측 노하우

## 실행 전 체크리스트

- [ ] 다른 프로그램 종료 (브라우저, IDE 등 — CPU 경합 방지)
- [ ] 전원 설정: "고성능" 모드 (노트북은 배터리 절약 모드에서 터보 부스트가 제한됨)
- [ ] 컴파일러 고정: 비교 대상 측정과 같은 MSVC (현재 기준 **19.44**). 새 머신 셋업은 아래 § 새 머신 셋업 참조
- [ ] Release 빌드 + ctest 전부 통과 확인 (`apex-agent queue build release`) — 테스트가 실패한 바이너리로 측정하지 않는다
- [ ] 벤치마크 실행 파일이 최신인지 확인 (`bin/release/bench_*.exe` 타임스탬프)

## 새 머신 셋업 (Windows)

R9 9950X 측정(2026-12) 때 정리한 절차. 핵심은 **기준 측정과 같은 컴파일러로 의존성까지 빌드**하는 것이다.

1. **Visual Studio Build Tools** (2022 또는 2026) + **MSVC v143 14.44** 컴포넌트
   - VS 2026 기본 툴셋 MSVC 14.52(cl 19.52)는 release(/O2)에서 코루틴 안 `boost::unordered_flat_map::find`를 오컴파일한다 (BACKLOG-266). release ctest 6건 실패, `MessageDispatcher::dispatch`가 등록된 핸들러를 못 찾는다
   - 설치: `setup.exe modify --installPath "<BuildTools 경로>" --add Microsoft.VisualStudio.Component.VC.14.44.17.14.x86.x64 --passive` (관리자 권한)
2. **vcpkg**: `VCPKG_ROOT`를 명시한다. vcvarsall이 VS 번들 vcpkg로 덮어쓰지만 `build-preflight.bat`이 원래 값을 복원한다
   - vcpkg가 CMake 4.4+를 쓰는 버전(2026-07 이후)이면 baseline의 benchmark 포트가 configure에서 실패한다 (BACKLOG-265). 우회: `git -C %VCPKG_ROOT% switch -c pin/cmake-4.3 1542813f40` 후 `bootstrap-vcpkg.bat`
3. **툴셋 고정**: overlay triplet으로 의존성도 14.44로 빌드한다
   ```cmake
   # <overlay 디렉토리>/x64-windows.cmake
   set(VCPKG_TARGET_ARCHITECTURE x64)
   set(VCPKG_CRT_LINKAGE dynamic)
   set(VCPKG_LIBRARY_LINKAGE dynamic)
   set(VCPKG_PLATFORM_TOOLSET v143)
   set(VCPKG_PLATFORM_TOOLSET_VERSION 14.44)
   ```
4. **환경 변수** (빌드·벤치마크 셸): `APEX_VCVARS_VER=14.44` (`build-preflight.bat`이 `vcvarsall -vcvars_ver`로 전달), `VCPKG_OVERLAY_TRIPLETS=<overlay 디렉토리>`
5. **의존성 선설치**: 전체 재빌드는 포트 하나가 2분 넘게 출력 없이 돌 수 있어 `queue build` 워치독에 걸린다. 프로젝트 루트에서 직접 설치해 둔다
   ```powershell
   & "$env:VCPKG_ROOT\vcpkg.exe" install --triplet x64-windows --x-install-root=vcpkg_installed --overlay-triplets=<overlay 디렉토리>
   ```
6. 툴셋을 바꿨으면 `build/Windows/release`를 지우고 다시 configure (CMake가 컴파일러 경로를 캐시한다)

## 알려진 함정

### tick_interval 설정
`bench_cross_core_latency`는 CoreEngine의 `tick_interval`에 민감하다.
100ms로 설정하면 10,000회 ping-pong에 최대 33분이 소요될 수 있다.
**1ms로 설정**하여 드레인 주기를 줄여야 한다. 현재 코드에 반영 완료.

### cross-core latency의 spin-wait
외부 스레드에서 spin-wait하면 CoreEngine 드레인 타이밍과 맞지 않아 타임아웃된다.
**`std::binary_semaphore`로 동기화**하여 해결. 현재 코드에 반영 완료.

### Google Benchmark cpu_time vs real_time
멀티스레드 벤치마크에서 `cpu_time`은 **벤치마크 메인 스레드만** 측정한다.
워커 스레드의 실행 시간은 포함되지 않으므로, 반드시 `->UseRealTime()`을 사용하고
`real_time`과 `items_per_second`를 기준으로 분석해야 한다.
메인 스레드도 워커로 참여시키면 cpu_time이 합리적인 값으로 채워진다.

### 벤치마크 워커 수 설정
스케일링 벤치마크(`architecture_comparison`, `scaling_diagnostics`)는 `bench_scaling_points.hpp`가
워커 수를 정한다: 모든 머신 공통 {1,2,3,4,8,16} + 논리 코어 이내의 {6,12,24,32} + 물리·논리 코어 수.
머신 간 비교는 공통 포인트로 하고, 나머지는 곡선 해상도용이다.
HyperThreading/SMT 영역(물리 코어 초과)에서는 확장률이 완만해지므로 **물리 코어 범위가 선형 확장 구간**이다.

### Per-core 확장률 해석
`*_Stateful`은 메시지마다 asio::post를 하고, 세션 맵 준비·해제와 스레드 생성·join까지 잰다.
Windows io_context는 IOCP라 post·실행마다 커널 호출과 핸들러 할당이 붙어, 이 값은 아키텍처보다 이벤트 루프 경로의 확장성을 보여 준다.
v0.6.5 이전 측정과 비교할 때만 쓴다.

아키텍처 확장성은 `*_Batched`로 본다. post 하나에 메시지 1,024개(CoreEngine drain 한도)를 담고, 준비를 마친 워커를 동시에 출발시켜 병렬 구간만 잰다.
세션 상태는 캐시 라인에 맞춘다. 워커들이 같은 힙에서 동시에 맵을 만들면 서로 다른 워커의 노드가 캐시 라인을 나눠 쓸 수 있다(false sharing).
`BM_PerCore_Batched64`는 묶음 크기 영향을 보는 참고값, `bench_scaling_diagnostics`는 메시지마다 post(`ParallelPhase`)와 asio 없는 연산만(`ComputeOnly`)이다.

### 측정 잡음
스케일링 벤치는 마지막 워커가 끝날 때까지를 잰다. 워커 하나만 느려져도 전체 값이 떨어진다.
- **affinity OFF는 실행마다 다르다.** Windows가 워커 둘을 한 물리 코어의 두 논리 코어(SMT 형제)에 놓는 실행이 있고, 그러면 3워커부터 워커당 처리량이 절반이 된다(R9 9950X, 같은 날 실행 사이에서도 갈림). 확장성은 affinity ON 값으로 판단한다.
- **affinity 적용 여부는 로그로 확인한다.** 실행 로그 첫머리에 `Affinity: ON (16 physical cores)`가 찍혀야 한다. PowerShell에서 `$x = if (...) { @('--affinity=on') } else { @() }`처럼 만든 인자는 문자열로 풀려 스플래팅(`@x`)이 깨지고, 플래그 없이 OFF로 돈다.

`run_all_benchmarks.ps1`은 이 두 벤치를 5회 반복(`--benchmark_repetitions=5`)으로 돌리고, 보고서는 중앙값을 쓴다.
순서 섞기(`--benchmark_enable_random_interleaving`)는 쓰지 않는다. 반복이 다 끝나야 결과를 찍어서, 출력 없이 2분이 지나면 프로세스를 죽이는 queue watchdog에 걸린다.

## 아키텍처 비교 벤치마크 설계 원칙

### 공정한 비교
- Shared 모델에는 **업계 표준 최적화**(64-shard mutex)를 적용한다
- 단순 `++counter` 대신 **현실적 핸들러 워크로드**(세션 조회 + 상태 수정)를 사용한다
- Per-core도 Shared도 동일한 워크로드를 처리해야 한다

### Per-core가 빛나는 워크로드
Per-core의 이점은 **stateful 메시지 처리**에서 극대화된다:
- 매 메시지마다 세션 맵 조회 + 상태 읽기/수정
- Per-core: 자기 세션 맵에 직접 접근 (lock 제로)
- Shared: 모든 스레드가 공유 세션 맵에 mutex로 접근
- 추가로, 단일 io_context의 내부 핸들러 큐 경합이 근본 병목

### Shared 모델의 진짜 병목
세션 mutex를 아무리 최적화해도 (샤딩, strand, lock-free 등),
**단일 io_context의 내부 핸들러 큐**가 근본적 병목으로 남는다.
io_context::run()을 여러 스레드가 호출하면 내부 동기화가 발생한다.
io_context 분리만이 이 병목을 해결한다.

## 보고서 생성

### 신규 버전 벤치마크 워크플로우
```bash
VERSION="v0.6.0.0"
BASELINE="v0.5.10.0"

# 1. Release 빌드
apex-agent queue build release

# 2. 전체 벤치마크 실행
for bench in mpsc_queue spsc_queue allocators ring_buffer frame_codec \
             dispatcher timing_wheel session_lifecycle serialization \
             cross_core_latency cross_core_message_passing \
             frame_pipeline session_throughput architecture_comparison; do
    apex_core/bin/release/bench_${bench}.exe \
        --benchmark_format=json \
        --benchmark_out=apex_core/benchmark_results/${bench}.json
done

# 3. 버전 디렉토리로 복사
mkdir -p docs/apex_core/benchmark/${VERSION}
cp apex_core/benchmark_results/*.json docs/apex_core/benchmark/${VERSION}/
# metadata.json 생성 (에이전트가 자동 처리)

# 4. 보고서 생성 (버전 비교)
python apex_tools/benchmark/report/generate_benchmark_report.py \
    --data-dir=docs/apex_core/benchmark \
    --baseline=${BASELINE} \
    --current=${VERSION} \
    --analysis=docs/apex_core/benchmark/analysis.json \
    --output=docs/apex_core/benchmark/report
```

### GitHub Pages 갱신
gh-pages 소스는 main의 `docs/gh-pages/`에 미러로 둔다. 하드웨어별 보고서는
`benchmark/{version}/{hardware}/standard.html`(표준 보고서)과 `report.html`(비교 보고서)로 올리고,
허브 `benchmark/index.html`의 해당 버전 카드에 링크를 추가한다.

1. main 미러 갱신: `docs/gh-pages/benchmark/` (허브 + 새 보고서) — 기능 브랜치 PR에 포함
2. gh-pages 브랜치 반영: 작업 브랜치를 건드리지 않도록 임시 워크트리에서 커밋한다
```bash
git fetch origin gh-pages
git worktree add --detach <임시 경로> origin/gh-pages
cp -r docs/gh-pages/benchmark/. <임시 경로>/benchmark/
git -C <임시 경로> add benchmark
git -C <임시 경로> commit -m "deploy: ..."
git -C <임시 경로> push origin HEAD:gh-pages
git worktree remove <임시 경로>
```

## Affinity 벤치마크

### `--affinity` 플래그

Integration 벤치마크(architecture_comparison, cross_core_latency, cross_core_message_passing)에 `--affinity=on` 플래그를 지정하면 물리 코어에 1:1 핀닝하여 실행한다.

```bash
# Affinity OFF (기본)
apex-agent queue benchmark apex_core/bin/release/bench_architecture_comparison.exe \
    --benchmark_format=json --benchmark_out=result.json

# Affinity ON
apex-agent queue benchmark apex_core/bin/release/bench_architecture_comparison.exe \
    --affinity=on --benchmark_format=json --benchmark_out=result_affinity.json
```

- `--affinity=on`: `CpuTopology::discover()` → 물리 코어 수만큼 `CoreAssignment` 구성
- 물리 코어 수 초과 워커는 핀닝하지 않음 (OS 자유 스케줄링) — 실제 서버 동작과 일치
- micro 벤치마크는 단일 스레드이므로 affinity 무관

### 원클릭 실행 스크립트

```powershell
powershell -ExecutionPolicy Bypass -File apex_tools/benchmark/run_all_benchmarks.ps1 -Hardware R9-9950X-16C32T [-Version v0.6.5.0] [-SkipBuild] [-Force]
```

빌드 → micro 10개 → integration OFF 6개 → integration ON 6개 순차 실행. 결과는 `docs/apex_core/benchmark/{version}/{hardware}/data/`에 저장.
`-Hardware`는 필수이고, 결과 폴더에 JSON이 이미 있으면 `-Force` 없이는 중단한다 (다른 머신 데이터 덮어쓰기 방지).
`metadata.json`은 실행 후에 작성한다.

### 하드웨어 비교 보고서

같은 버전을 두 머신에서 잰 결과를 비교한다 (스케일링, 확장 한계 분해, 아키텍처, affinity, 코어 간 통신, 컴포넌트).

```bash
python apex_tools/benchmark/report/generate_hardware_comparison.py \
    --data-dir=docs/apex_core/benchmark --version=v0.6.5.0 \
    --target=R9-9950X-16C32T --reference=i7-14700-20C28T \
    --target-label "R9 9950X" --reference-label "i7-14700" \
    --analysis=docs/apex_core/benchmark/v0.6.5.0/R9-9950X-16C32T/comparison_analysis.json \
    --output=docs/apex_core/benchmark/v0.6.5.0/R9-9950X-16C32T/benchmark_report.html
```

분석 JSON 키: `summary`, `method`, `scaling`, `diagnostics`, `architecture`, `affinity`, `cross_core`, `components`, `conclusion` (문자열 또는 문자열 배열).

## 향후 실측 계획

- **Linux Docker**: 풀 인프라(Gateway + Kafka + Redis + PostgreSQL) 기반 실측 — Windows 환경 결과의 최종 검증
- **NUMA 멀티소켓**: 실제 NUMA 효과 측정 (현재 단일 소켓 환경에서는 미검증)
- **lock-free SessionMap**: `boost::concurrent_flat_map`으로 교체 후 io_context 병목 결정적 검증
