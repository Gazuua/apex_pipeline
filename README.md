# Apex Pipeline

C++23 코루틴 기반 고성능 서버 프레임워크 모노레포.
자체 네트워크 프레임워크 위에 MSA 아키텍처 (Gateway → Kafka → Services → Redis/PostgreSQL) 를 구축하는 프로젝트.

## Performance — Per-core Architecture

<div align="center">
<img src="docs/apex_core/benchmark/architecture_scaling.png?v=3" alt="R9 9950X 아키텍처별 처리량 — Per-core vs Shared" width="800"/>
</div>

<table>
<tr><td>

**Per-core io_context** 아키텍처는 워커 수에 비례해 처리량이 늘어납니다. 균일 16코어 **R9 9950X**에서 16워커가 1워커의 **13.2배**(효율 83%)였고, asio 없이 연산만 돌린 상한(13.3배)과 같습니다.

Shared 모델은 세션 맵을 **64샤드**로 나눠도(업계 표준 최적화) 8워커 198M msg/s에서 멈추고, 16워커에서는 Per-core의 1/26입니다.

</td></tr>
</table>

<table>
<thead>
<tr>
<th></th>
<th align="center">1워커</th>
<th align="center">4워커</th>
<th align="center">8워커</th>
<th align="center">16워커</th>
<th align="center">32워커</th>
</tr>
</thead>
<tbody>
<tr>
<td><b>🟢 Per-core</b></td>
<td align="center">182M msg/s</td>
<td align="center"><b>718M</b></td>
<td align="center"><b>1,385M</b></td>
<td align="center"><b>2,412M</b></td>
<td align="center"><b>2,267M</b></td>
</tr>
<tr>
<td><b>🟡 Shared (64-shard)</b></td>
<td align="center">67M</td>
<td align="center">162M</td>
<td align="center">198M</td>
<td align="center">93M</td>
<td align="center">118M</td>
</tr>
<tr>
<td><b>🟣 Shared (lock-free)</b></td>
<td align="center">69M</td>
<td align="center">103M</td>
<td align="center">187M</td>
<td align="center">262M</td>
<td align="center">347M</td>
</tr>
<tr>
<td><b>📈 Per-core 확장 (1워커 대비)</b></td>
<td align="center">1.0x</td>
<td align="center"><b>3.9x</b></td>
<td align="center"><b>7.6x</b></td>
<td align="center"><b>⚡ 13.2x</b></td>
<td align="center"><b>12.4x</b></td>
</tr>
</tbody>
</table>

> 📊 [**벤치마크 보고서 허브**](https://gazuua.github.io/apex_pipeline/benchmark/) · [v0.6.5 R9 9950X vs i7-14700](https://gazuua.github.io/apex_pipeline/benchmark/v0.6.5.0/R9-9950X-16C32T/report.html) · [v0.6.5 i7-14700 3-way 비교](https://gazuua.github.io/apex_pipeline/benchmark/v0.6.5.0/i7-14700-20C28T/report.html) · [v0.6.5 i5-9300H 3-way 비교](https://gazuua.github.io/apex_pipeline/benchmark/v0.6.5.0/i5-9300H-4C8T/report.html)

<details>
<summary>💡 <b>왜 Per-core는 선형으로 늘고, Shared는 정체하는가?</b></summary>
<br/>
<table>
<tr>
<td width="50%">

**🟢 Per-core — 선형 확장**

각 워커가 **독립된 `io_context`를 소유**하고, 자기 세션 맵에만 접근합니다.

- Lock이 **존재하지 않음** (lock-free가 아닌 lock-없음)
- 워커 간 공유 상태 **제로** → 캐시 라인 경합 없음
- 워커를 늘린 만큼 처리량이 늘어남 (1→16워커 13.2배, 2.41G msg/s)

</td>
<td width="50%">

**🟡 Shared — 처리량 정체**

모든 워커가 하나의 `io_context`에서 `run()`을 호출하고, 세션 맵을 함께 씁니다.

- 세션 mutex를 **64샤드로 분산**해도 (업계 표준 최적화)
- `io_context` 하나와 세션 잠금을 함께 쓰는 비용이 남음
- 8워커 198M msg/s가 정점, 워커가 CCD 두 개에 걸치는 12워커부터 89M으로 절반 아래
- lock-free 맵(`concurrent_flat_map`)도 16워커 262M으로 Per-core의 1/9

</td>
</tr>
</table>

**결론:** lock 최적화(샤딩, lock-free 맵)만으로는 한계가 있습니다. `io_context`와 데이터를 워커별로 나눠야 코어 수만큼 확장되고, 이것이 Apex Core가 per-core shared-nothing 구조를 택한 이유입니다.

<sub>측정 환경: AMD Ryzen 9 9950X (Zen 5, 16C/32T 균일 코어, CCD 2개, L3 64MB) · DDR5-6000 32GB · Windows 11 · MSVC 19.44 C++23 Release · 워커를 물리 코어에 고정(affinity ON) · 5회 반복 중앙값 · 워크로드: 워커당 세션 1,000개, 메시지 2,097,152개(세션 조회 + 상태 수정)를 post 하나에 1,024개씩</sub><br/>
<sub>※ post당 1,024개는 Apex Core가 코어 간 메시지를 한 번에 꺼내 처리하는 최대 개수(<code>drain_batch_limit</code> 기본값)입니다. 메시지마다 <code>post</code>하면 9950X도 16워커에서 4.0배(i7-14700은 3.0배)에 그칩니다. 메시지 하나에 547ns가 들고 그중 연산은 4.8ns라, io_context post/run 비용(Windows IOCP)이 처리량을 정합니다. P/E 하이브리드 코어와는 무관합니다 — <a href="https://gazuua.github.io/apex_pipeline/benchmark/v0.6.5.0/R9-9950X-16C32T/report.html">R9 9950X 비교 보고서</a>.</sub>
</details>

## 아키텍처

### Per-core Shared-nothing 모델

Apex Core는 **shared-nothing** 아키텍처를 채택합니다. 각 코어가 자신만의 `io_context`, 세션 맵, 메모리 할당기를 소유하며, 코어 간에 공유되는 상태가 없습니다. Lock이 아예 존재하지 않으므로 lock-free 자료구조의 CAS 오버헤드조차 발생하지 않고, 코어를 추가하면 처리량이 선형으로 증가합니다(R9 9950X에서 16워커 13.2배, [위 측정](#performance--per-core-architecture)).

코어 간 통신이 필요한 경우(브로드캐스트, 크로스코어 요청 등)에는 SPSC all-to-all mesh를 사용합니다. 코어 쌍마다 전용 단방향 큐(N×(N-1)개)를 두어 CAS 없이 O(1) enqueue/dequeue를 달성합니다.

**CPU Affinity + NUMA Binding**: 워커 스레드를 물리 코어에 1:1 핀닝하여 캐시 히트율을 극대화합니다. Intel 하이브리드 아키텍처(Alder Lake+)에서는 P-Core를 우선 할당하고, 멀티소켓 서버에서는 NUMA `set_mempolicy`로 로컬 메모리 접근을 보장합니다. `num_cores = 0`이면 물리 코어 수를 자동 감지하여 HT/SMT 시블링 제외 후 최적 워커 수를 결정합니다.

### 3계층 메모리 아키텍처

| 계층 | 구현 | 역할 |
|------|------|------|
| L1 로컬 캐시 | CoreAllocator (BumpAllocator / ArenaAllocator / SlabAllocator) | per-core 메모리 관리, 락 프리 |
| L2 | Redis (RedisMultiplexer) | 코어 간 공유 캐시 |
| L3 | PostgreSQL (PgPool) | 영속 저장소 |

- **BumpAllocator**: 요청 수명 — 요청 처리 후 한 번에 해제
- **ArenaAllocator**: 트랜잭션 수명 — 트랜잭션 단위 할당/해제
- **SlabAllocator**: 객체 풀 — Session 등 고정 크기 객체 재사용

### SharedPayload

cross-core 메시지 공유를 위한 atomic refcount 기반 zero-copy 구조체. 코어 간 메시지 전달 시 데이터 복사 없이 소유권만 이전.

### 다음

- **v1.0.0.0 — 프레임워크 완성**

> 상세 로드맵: `docs/Apex_Pipeline.md` §10

## AI Agent-Driven Development

<div align="center">
<img src="docs/apex_common/showcase/agent_ecosystem_arch.svg" alt="AI Agent-Driven Development Ecosystem Architecture" width="860"/>
</div>

<table>
<tr><td>

사람이 **"무엇을 만들 것인가"** 에만 집중할 수 있도록, 개발의 기계적 단계를 에이전트가 자율적으로 수행하는 생태계입니다.
Go 데몬이 세션을 넘어 상태를 관리하고, Hook이 규칙을 물리적으로 강제하며, 7개 리뷰 에이전트가 병렬로 코드를 분석·수정합니다.

</td></tr>
</table>

<table>
<thead>
<tr>
<th>시스템</th>
<th align="center">역할</th>
<th align="center">핵심 지표</th>
</tr>
</thead>
<tbody>
<tr>
<td><b>🟢 apex-agent</b></td>
<td>Go 데몬 + SQLite — 브랜치 상태 머신, 백로그 추적, 빌드/머지 큐 락, 웹 대시보드 4페이지 (관찰 전용)</td>
<td align="center"><b>11,000+ LOC</b> · 4 모듈 · 14 테스트 패키지</td>
</tr>
<tr>
<td><b>🔵 Auto-Review</b></td>
<td>도메인 전문 리뷰어 병렬 디스패치 — 찾고, 고치고, 백로그에 등록</td>
<td align="center"><b>7 병렬 에이전트</b> · Zero-approval Fix</td>
</tr>
<tr>
<td><b>🟣 FSD-Backlog</b></td>
<td>백로그 스캔→선별→구현→머지 완전 자율 (확신 없으면 멈춤)</td>
<td align="center"><b>4-Phase</b> · Confidence-gated</td>
</tr>
<tr>
<td><b>🟡 Hook Gates</b></td>
<td>PreToolUse 레벨에서 빌드/머지/편집을 물리적 차단 — 우회 불가</td>
<td align="center"><b>6 강제 게이트</b> · 수동 개입 0</td>
</tr>
</tbody>
</table>

> 🏗️ [**인터랙티브 아키텍처 쇼케이스**](https://gazuua.github.io/apex_pipeline/) — 전체 생태계 아키텍처, HTTP 대시보드, 플로우차트, 상태 머신, 라이프사이클 상세

## 빌드

### Prerequisites

- **C++23 컴파일러**: MSVC 2022 (v19.40+) 또는 GCC 14+
- **CMake** 3.25+, **Ninja**
- **vcpkg** (`VCPKG_ROOT` 환경변수 설정)

### Windows

```bat
build.bat          # Debug 빌드 + 테스트
build.bat release  # Release 빌드
```

### Linux

```bash
./build.sh          # Debug 빌드 + 테스트
./build.sh release  # Release 빌드
```

### CMake Presets

| Preset | 설명 |
|--------|------|
| `debug` | Debug 빌드 (기본) |
| `release` | Release 빌드 |
| `asan` | AddressSanitizer (GCC/Clang) |
| `tsan` | ThreadSanitizer (GCC/Clang) |
| `ubsan` | UndefinedBehaviorSanitizer (GCC/Clang) |
| `iouring` | io_uring 백엔드 (Linux) |

## 인프라

### 개발 환경 (Docker Compose)

Kafka, Redis x4, PostgreSQL, PgBouncer를 로컬에 기동합니다.

```bash
cd apex_infra
docker compose up -d                              # 기본 인프라
docker compose --profile observability up -d       # + Prometheus/Grafana
docker compose down -v                             # 초기화
```

### K8s (minikube) 배포

Helm 차트로 전체 스택을 K8s에 배포합니다. 상세: `apex_infra/k8s/apex-pipeline/README.md`

```bash
cd apex_infra/k8s/apex-pipeline
./scripts/local-setup.sh    # minikube 시작 → Helm install → test
./scripts/local-teardown.sh # 정리
```

### E2E 테스트 환경

서비스 바이너리 + 전체 인프라를 Docker로 기동하여 End-to-End 테스트를 실행합니다.

```bash
docker compose -f apex_infra/docker/docker-compose.e2e.yml up -d --wait
```

### Docker 이미지

| 이미지 | 파일 | 설명 |
|--------|------|------|
| Tools Base | `apex_infra/docker/tools-base.Dockerfile` | gcc14+cmake+sccache+vcpkg CLI |
| CI | `apex_infra/docker/ci.Dockerfile` | tools-base + vcpkg 의존성 사전 설치 |
| Services | `apex_infra/docker/service.Dockerfile` | 통합 서비스 (ARG 파라미터화) |
| Bake | `apex_infra/docker/docker-bake.hcl` | 서비스 빌드 매트릭스 |

## 현재 상태 — v0.6.5.0

### 완료

- **v0.6.5.0 — 옵저빌리티 + 코어 강화 + 대시보드 관찰 전용화**
  - Loki+Vector+Grafana 옵저빌리티 스택 — KafkaSink 제거, log-svc C++ 폐기, apex-observability Helm 차트 (BACKLOG-199)
  - Acceptor per-IP 연결 제한 — owner-shard 패턴, cross_core_call 기반 no-locking (BACKLOG-256)
  - NUMA 바인딩 + Core Affinity — 물리 코어 1:1 핀닝, P/E 코어 분류, NUMA set_mempolicy, topology auto-discovery (BACKLOG-40)
  - 대시보드 관찰 전용화 — 세션 서버+Branches 페이지+local_branches 제거, 4페이지 체제 (BACKLOG-260)

- **v0.6.4.0 — CI/CD 고도화 (BACKLOG-178,147,190,217)**
  - 서비스 이미지 빌드 파이프라인 (PR/main 분기, debug/release preset)
  - docker-compose 스모크 테스트 (health check + 서비스 기동 검증)
  - Argo Rollouts canary 배포 (10→50→100%, Helm Rollout CRD 지원)
  - 조건부 태깅 (sha/latest/main), auto-tag (CI 전체 통과 시 버전 태그 자동 생성)
  - 3단계 검증 파이프라인 (e2e → smoke → helm-validation)

- **시크릿 관리: SecureString 메모리 제로화 + ESO/AWS SM 연동 + per-service RBAC (PR #201,#209, BACKLOG-135,198,252)**
  - `SecureString` 래퍼 (copyable, 각 복사본 독립 제로화) — Kafka SASL, Redis, PG, Gateway, JWT password 필드 전체 적용
  - External Secrets Operator + AWS Secrets Manager Helm 템플릿 (로컬 `enabled: false`)
  - Per-service SecretStore + ServiceAccount RBAC 격리 — 서비스별 IAM role 기반 AWS SM 접근 제한

- **보안+게이트웨이: SecureString constant-time 비교 + Gateway 라이프사이클/포인터 소탕 (PR #204, BACKLOG-245,250,251)**
  - `SecureString::constant_time_equal()` — XOR 누적 기반 타이밍 사이드채널 방지
  - Gateway RL RedisAdapter → Server::add_adapter() 라이프사이클 통합 (graceful shutdown 포함)
  - GatewayPipeline rate_limiter_ atomic 제거 → 초기화 전용 plain pointer

- **보안: SecureString SSO 버퍼 소멸/move 시 제로화 (PR #205, BACKLOG-246)**
  - 소멸자에서 `sizeof(std::string)` 전체 제로화 — SSO 버퍼 잔류 데이터 방지
  - move 생성자/대입에서 소스 객체 SSO 버퍼 제로화

- **서비스: Whisper O(1) core routing (PR #208, BACKLOG-149)**
  - Auth SessionStore에 `core_id`를 `"session_id:core_id"` 형태로 Redis 저장
  - Chat whisper에서 파싱 후 실제 `core_id`를 MetadataPrefix에 설정
  - Gateway ResponseDispatcher가 단일 코어에만 post → O(N_cores) → O(1)

- **코어: Acceptor per-IP 연결 제한 (PR #211, BACKLOG-256)**
  - Seastar-style owner-shard 패턴 — `hash(IP) % num_cores`로 담당 코어 결정
  - mutex/atomic 없는 진정한 no-locking, shared-nothing 원칙 완전 준수
  - `ServerConfig::max_connections_per_ip = 100` (0=비활성)

- **인프라: Helm Chart.lock 커밋 + charts/ tgz gitignore (PR #198)**
  - 빌드 재현성을 위한 Chart.lock 버전 관리, 패키징 산출물 gitignore 처리

- **테스트: smoke test Chat Service 타임아웃 수정 (PR #197, BACKLOG-241)**
  - Chat Service health check 타임아웃 튜닝으로 CI 안정성 개선

- **코어+서비스: BlockingTaskExecutor — CPU-bound offload (PR #196, BACKLOG-146)**
  - `BlockingTaskExecutor`: awaitable thread pool wrapper (Server 소유, 기본 2스레드)
  - `ServiceBase::blocking_executor()` 접근자로 모든 서비스에서 사용 가능
  - AuthService bcrypt verify/hash를 thread pool offload → 코어 IO 스레드 블로킹 해소

- **도구: 워크스페이스 모듈 + blocked_reason Phase 1 (PR #195, BACKLOG-238,239)**
  - apex-agent 워크스페이스 관리 모듈, 핸드오프 blocked_reason 상태 추적

- **코어: HttpServerBase + AdminHttpServer — 런타임 로그 레벨 동적 전환 (PR #193, BACKLOG-179)**
  - `AdminHttpServer`: `PUT /log-level?level=debug|info|warn|error` API
  - `AdminConfig { enabled, port }` — `admin.enabled = true`이면 자동 시작

- **코어: SocketBase virtual interface — OpenSSL 의존 해소 (PR #191, BACKLOG-133)**
  - `SocketBase` 추상 인터페이스 → `TcpSocket`/`TlsSocket` 구체 구현 분리
  - `apex_core`에서 OpenSSL 직접 의존 제거

- **도구: notify merge 통합 — 머지 유일 진입점 (PR #174, BACKLOG-234)**
  - `handoff notify merge`가 데몬 파이프라인에서 lock→export→rebase→push→merge→finalize를 원자적 수행
  - `gh pr merge` 직접 호출 전면 차단, `queue merge` CLI 서브커맨드 제거

- **v0.6.3.0 — K8s manifests + Helm 차트 서비스 오케스트레이션 (PR #147)**
  - umbrella+library chart, 2-release 네임스페이스 분리, expand_env Secret 주입
  - Bitnami 하이브리드 인프라, minikube 로컬 검증

- **도구: IPC ctx 전파 + Dispatcher 통합 + client 재사용 (BACKLOG-189,193,194, PR #150)**
  - Store Querier에 context 전파, dispatch 패키지 공유 인터페이스, sync.Once 싱글톤 client

- **테스트: CORE+SHARED 유닛 테스트 커버리지 보강 (PR #146, BACKLOG-148/191/192)**
  - 핵심 경로 22건 추가, AdapterBase init 롤백 수정

- **도구: 큐 히스토리 이벤트 로그 + 백로그 updated_at 버그 수정 (PR #145)**
  - queue_history 테이블, Build/Merge 좌우 분리 대시보드, 시간 범위 필터, 무한 스크롤

- **v0.6.2.0 — Docker 멀티스테이지 빌드 고도화**
  - CI 이미지 2단계 분리 (tools-base + ci), Docker Bake 서비스 통합 (3개 Dockerfile → 1개 + Bake 타겟)
  - sccache 컴파일 캐시 (BuildKit cache mount), MSVC CI 빌드 도입
  - Trivy 보안 스캔, RSA 키 런타임 마운트 (이미지에서 완전 제거)

- **v0.6.1.0 — Prometheus 메트릭 노출**
  - Beast HTTP /metrics 엔드포인트, MetricsRegistry 3패턴, 17개 메트릭, 서비스 등록 API

- **도구: cleanup 4단계 확장 (BACKLOG-170, PR #135)**
  - 워크스페이스 복사본 브랜치 정리 + 폴링 최적화 (BACKLOG-183)

- **문서: 로그 패턴 가이드 (PR #134)**
  - 정상/비정상 패턴, 트러블슈팅, 44개 컴포넌트 맵

- **도구: HTTP 대시보드 (BACKLOG-154,159, PR #130)**
  - `localhost:7600` Go 템플릿+HTMX 다크 테마, 빌드 lock PID 자식 이관 수정

- **v0.5.11.0 — ScopedLogger 로깅 인프라**
  - ScopedLogger 클래스 신규 구현 (std::source_location, compile-time format, core_id/session_id/corr_id 구조화 태그)
  - 레거시 log_helpers.hpp + APEX_SVC_LOG_METHODS 폐기, 전 레이어 마이그레이션 + 로그 충실화
  - 85/85 유닛 통과

- **v0.5.10.7 — ASAN UAF 수정 (Session core_executor_ 분리)**
  - Session에 core_executor_ 멤버 추가, timer/write_pump에서 소켓 executor 대신 올바른 core의 io_context executor 사용
  - CI 전체 통과 (ASAN/TSAN/GCC/UBSAN/E2E)

- **도구: notification 시스템 제거 (BACKLOG-164)**
  - 알림/ack/probe 전면 삭제, 상태 전이 + FIXING 백로그 체크만 유지

- **도구: 백로그 JSON 통합 (BACKLOG-163)**
  - DB(SQLite)가 source of truth, JSON은 git 백업 전용
  - 레거시 BACKLOG.md → BACKLOG.json export 체계 완성

- **도구: MSVC release 빌드 C4189 미사용 변수 경고 수정 (PR #125)**

- **도구: 백로그 정합성 강화 (BACKLOG-160)**
  - ExportHistory: RESOLVED 항목 → BACKLOG_HISTORY.md 자동 이관 (중복 방지, 마커 복원)
  - backlog update CLI: 필드별 메타 수정 + `--position` 섹션 내 재배치
  - validate-backlog hook: BACKLOG 파일 직접 편집 차단 (대소문자 무관)
  - MergePipeline 자동 커밋: export→commit→push→checkout main→IPC 일괄 처리
  - backlog export: stdout 출력 → 파일 직접 쓰기로 전환

- **도구: apex-agent workflow 공유 레이어 (#119)**
  - CLI 인라인 로직을 `internal/workflow/` 패키지로 추출 (HTTP 대시보드 기틀)
  - IPCFunc 추상화 — CLI/HTTP 동일 파이프라인 호출 가능
  - 백로그 자동 동기화: notify start 시 import, notify merge 시 rebase→import→export
  - BACKLOG-157: rebase abort 에러 핸들링 (경고 로그 + 수동 복구 안내)
  - 단위 테스트 20개 + CI PASS

- **도구: apex-agent Go 백엔드 완전 재작성 (#126)**
  - bash 11종(~2,080줄) → Go 단일 바이너리(14,000+ LOC) 전면 재작성
  - 데몬 모드 (Named Pipe/Unix Socket IPC) + SQLite WAL 상태 저장소
  - 4개 모듈: Hook Gate, Backlog 강타입 관리, Handoff 상태머신, Queue FIFO 빌드·머지 큐
  - 6개 hook 게이트 + E2E 테스트 14 패키지 전체 PASS + CI Go 파이프라인

- **v0.5.10.6 — RedisAdapter close UAF 방어**
  - CancellationToken per-core 프리미티브 (어댑터 코루틴 추적/취소)
  - AdapterBase 범용 cancellation 인프라 (spawn/cancel/wait, 2단계 close)
  - RedisMultiplexer reconnecting_ 플래그 → cancellation_signal 기반 전환
  - Server shutdown 재배치 (adapter close → CoreEngine stop 이전으로)

- **v0.5.10.5 — FSD 백로그 소탕 (Gateway)**
  - GatewayPipeline template policy 리팩토링 + 에러 경로 단위 테스트

- **v0.5.10.4 — FSD 백로그 소탕 (AdapterState + 테스트)**
  - AdapterState 노출, Auth/Chat 비즈니스 로직 테스트

- **v0.5.10.3 — FSD 백로그 소탕 (어댑터 인프라)**
  - KafkaSecurityConfig, TransportContext, AdapterState 3-state, drain/stop 분리

- **v0.5.10.2 — Session UAF 소멸 순서 수정**
  - Server::~Server()에 명시적 파괴 순서 추가 (listeners → schedulers → core_engine)
  - 미완료 코루틴의 intrusive_ptr\<Session\> UAF 방지

- **v0.5.10.1 — 보안 시크릿 관리 + Blacklist 정책**
  - Redis 4인스턴스 requirepass 적용, PgBouncer 동적 userlist 생성
  - expand_env() apex_shared 추출, TOML ${VAR:-default} 패턴 통일
  - blacklist_fail_open 설정 추가 (기본값 fail-close), GatewayError::BlacklistCheckFailed 도입

- **v0.5.10.0 — SPSC All-to-All Mesh**
  - CoreEngine MPSC inbox → SPSC all-to-all mesh 전환 (N×(N-1) 전용 큐)
  - CAS contention 제거 + cache line bouncing 감소로 크로스코어 레이턴시 개선
  - co_post_to() awaitable API 추가 (backpressure 지원)
  - post_to() 동기 API (SPSC for core threads, asio::post fallback for non-core)
  - BroadcastFanout asio::post 기반 마이그레이션

- **도구: `/fsd-backlog` 백로그 소탕 자동화** — 슬래시 커맨드 한 번으로 백로그 스캔→선별→구현→머지 완전 자율 수행

- **v0.5.9.0 — Tier 3 아키텍처 정비 + 저작권 헤더 + Full Auto-Review**
  - SessionId 강타입화 (`enum class SessionId : uint64_t`)
  - core→shared 역방향 의존 해소 (forwarding header deprecated → 직접 include 전환 완료)
  - ErrorCode 분리, spawn_tracked 도입
  - 전체 소스/스크립트 MIT License 저작권 헤더 추가 (336개 파일)
  - apex-agent 멀티 에이전트 인수인계 시스템 (핸드오프)
  - Full Auto-Review v0.5.9.0 (37건 발견: CRITICAL 1 + MAJOR 14 + MINOR 22, 13건 수정)
  - CRITICAL: connection_handler async_write UB 수정 (async_send_raw→enqueue_write_raw)
  - 보안: bcrypt 해시 로그 노출 제거, Docker non-root 실행 전환 (3 서비스)
  - 버전 불일치 통일 (vcpkg.json, CMakeLists.txt → 0.5.9)

- **v0.5.8.1 — BACKLOG 일괄 소탕**
  - CRITICAL 1건 + MAJOR 9건 + MINOR 3건 해결
  - 71/71 유닛 통과 + CI 전체 통과

- **v0.5.8.0 — CI 파이프라인 확장**
  - build matrix 루트 빌드 통합 (apex_core + apex_shared 동시 검증, MSVC 포함)
  - UBSAN CMake preset 추가 (`linux-ubsan`)
  - 서비스 Dockerfile 3개 (Gateway/Auth/Chat) + docker-compose.e2e.yml Docker 기반 서비스 기동
  - CI E2E job: docker compose `--wait` 기동 후 `apex_e2e_tests` 실행
  - Nightly Valgrind workflow: unit + E2E + 스트레스 12개 (cron + workflow_dispatch)
  - 71/71 유닛 테스트 통과 + CI 전체 통과

- **v0.5.7.0 — 코드 위생 확립**
  - `.clang-format` 도입 (Allman brace, 120자, 4칸 인덴트) + 전체 274파일 일괄 포맷팅
  - `.git-blame-ignore-revs` 등록, CI `format-check` job 추가 (clang-format 21.1.8 고정)
  - `apex_set_warnings()` 정의 + 전 타겟 적용 (MSVC `/W4 /WX`, GCC `-Wall -Wextra -Wpedantic -Werror`)
  - 컴파일러 경고 전수 수정 (missing-field-initializers, unused-parameter, redundant-move 등)
  - FileWatcher flaky 테스트 수정 (NTFS 타임스탬프 캐싱 우회)
  - 71/71 유닛 통과 + CI 전체 통과 (GCC, ASAN, TSAN, MSVC)

- **v0.5.6.0 — Post-E2E 코드 리뷰 + 프레임워크 인프라 정비**
  - 10개 관점 체계 리뷰 (46건 발견), ~35건 직접 수정
  - 코어 인프라 확장 D2-D7: server.global\<T\>, wire_services 자동 배선, spawn tracked API, ConsumerPayloadPool
  - ChannelSessionMap per-core shared_mutex 완전 제거, GatewayGlobals 소유권 Server 이관
  - auto-review 5명 (CRITICAL 4 + MAJOR 5 추가 수정, 보안 취약점 1건 포함)
  - 71/71 유닛 통과

- **v0.5.5.2 — 로그 디렉토리 구조 확립**
  - async logger + daily_file_format_sink + exact_level_sink 조합
  - 서비스별/레벨별/날짜별 파일 로깅 구조화
  - 프로젝트 루트 자동 탐지, service_name TOML 설정 + 검증
  - 71/71 유닛 통과

- **v0.5.5.1 — E2E 인프라 수정 + 서비스 체인 검증**
  - 빌드 인프라: BUILD_TESTING=ON (CMakePresets), include(GoogleTest), CTest E2E 제외(-LE e2e)
  - 코어 프레임워크: MessageDispatcher default handler, Server post_init_callback, multi-listener sync_default_handler
  - Gateway: TcpBinaryProtocol listen, TOML 구조 수정, GatewayService 배선(pipeline+router), ResponseDispatcher 정식 배선, 시스템 메시지 처리(AuthenticateSession)
  - Auth/Chat Service: CoreEngine 기반 전환(standalone→정식), 어댑터 init(engine), bcrypt 시드, PG search_path
  - DB 스키마: locked→locked_until, token_family 추가, SQL 컬럼명 수정(id→room_id/message_id)
  - E2E Fixture: 바이너리 경로 주입, working directory, JWT 키 수정, 디버그 로그
  - Server::run() sync_default_handler Phase 3.5 타이밍 수정 (multi-listener handler 동기화)
  - E2E response_topic 정합성 복구 (Auth/Chat → gateway.responses)
  - test_redis_adapter ASAN heap-use-after-free 수정 (소멸 순서 보장)
  - 71/71 유닛 테스트 통과 + 11/11 E2E 통과 (CI ASAN/TSAN 포함 전체 통과)

- **v0.5.5 — 서비스 체인 완성**
  - PR #30 리뷰 이슈 8건 수정 (kafka_envelope overflow 보호, spdlog 의존성 제거, JWT uid claim string 전환, JwtVerifier copy/move 삭제, GatewayPipeline config DI, auth exempt 화이트리스트 TOML, gateway_config_parser exempt 파싱, gateway.toml HS256 제거)
  - Auth Service 완성: MessageDispatcher 기반 핸들러, login/logout/refresh_token (PG+Redis+bcrypt+JWT RS256), EnvelopeMetadata 캐시 패턴, TOML 기반 부트스트랩 main.cpp
  - Chat Service 완성: 8개 핸들러 FBS+PG+Redis (create_room, join, leave, list, send_message, whisper, global_broadcast, chat_history), TOML 기반 부트스트랩 main.cpp
  - E2E 테스트 인프라: RS256 테스트 키, HS256→RS256 테스트 전환, E2E fixture launch/teardown, E2E TOML 설정 3개
  - 56/56 테스트 통과

- **v0.5.4.2 — auto-review 21건 수정 완료**
  - Critical: UAF·바이트오더·JWT 5건 수정
  - Important: 14건 수정
  - Minor: 2건 수정
  - 6건 에스컬레이션 → 백로그 이전
  - 56/56 테스트 통과, CI 통과

- **v0.5.4.1 — Wave 2 패치 (auto-review + 백로그 수정)**
  - Mock 어댑터 인프라 (Kafka, Redis, PG) + Gateway/Auth/Chat 단위 테스트 신설
  - Redis 파라미터 바인딩 API (RedisMultiplexer) + Auth/Gateway 인젝션 방어 마이그레이션
  - Gateway 동시성 수정: ResponseDispatcher Kafka→core post, Rate Limiter per-core 설정 교체
  - Gateway 기능 보강: PubSub WireHeader v2, JWT user_id Kafka 전달, 환경변수 치환, 구독 상한
  - 테스트 품질: sleep 제거 → 시간 주입/poll_now 패턴, 56/56 테스트 통과

- **v0.5.4.0 — 서비스 체인 Wave 2 (Gateway + Auth + Chat + E2E)**
  - Gateway MVP: TLS 종단 (OpenSSL), JWT 검증 (jwt-cpp), msg_id 기반 Kafka 라우팅, TOML hot-reload
  - Rate Limiting 3계층: Per-IP Sliding Window (TimingWheel) / Per-User Redis / Per-Endpoint Config
  - Auth Service: JWT 발급/검증/블랙리스트, bcrypt 해싱, Redis 세션 관리, PostgreSQL 사용자 저장소
  - Chat Service: 방 관리, 메시지/귓속말, 히스토리, PubSub 기반 전역 브로드캐스트
  - E2E 통합 테스트 6개 시나리오 (인증 → 채팅 → 브로드캐스트 전체 경로)

- **v0.5.0.0 — Protocol concept 기반 의존성 역전 + 어댑터 회복력 + WebSocket MVP**
  - Protocol concept 기반 의존성 역전: core=concept 정의, shared=구현 (TcpBinaryProtocol, WebSocketProtocol)
  - Server 비템플릿 리팩터링 + `listen<P>(port)` 멀티 프로토콜 지원
  - ListenerBase virtual (lifecycle) + ConnectionHandler\<P\> (zero-overhead I/O)
  - per-session write queue (std::deque + write_pump 코루틴)
  - CircuitBreaker (plain class, composition) + AdapterState 상태 머신
  - Redis AUTH/ARRAY 응답 파싱, 어댑터 retry/reconnect, DLQ (Dead Letter Queue)
  - 공유 프로토콜 스키마 4종 (apex_shared/lib/protocols/)
  - 단위 테스트 48 → 51 (신규 28 TC), auto-review 4라운드 Clean

- **v0.4.5.2 — auto-review 감도 강화 + 코드 리뷰 이슈 수정 + 리뷰 피드백 반영**
  - auto-review 감도 강화 (체크리스트, threshold 50%, cross-domain 관심사) + cross-cutting 리뷰어 신설 → 12명 체제
  - 코드 리뷰 이슈 6건 수정: PendingCommand UAF, silent disconnect 로깅, 어댑터 init 실패 throw, RingBuffer shrink 등
  - 리뷰 피드백 반영: SessionManager::tick() shrink_to_fit 60초 주기, RedisMultiplexer 주석 보강, 백로그 정리, clangd 경로 수정

- **v0.4.5.1 — Full auto-review + 문서 정비 + 프로세스 개선**
  - Full auto-review v0.4.5.0: 11명 리뷰어, 코드 4건 수정
  - 문서 타임스탬프 전수 보정 (93건)
  - BACKLOG.md 신설 + 원본 문서 TODO/백로그 전수 제거
  - CLAUDE.md 압축 분할 (116줄 → 54줄, 상세는 하위 CLAUDE.md로 분리)
  - auto-review re_review_scope 기반 스마트 재리뷰 판단 도입
  - 빌드 무한대기 규칙 + 타임스탬프 date 명령 강제 지침
  - CI Linux vcpkg binary cache 경로 수정
  - Full auto-review v0.4.5.1: Round 1 Clean, 문서 수정 2건
  - 프로세스 개선 3건: start 시그널 타이밍 해소, 빌드 역할 분리, 팀 해산 책임 명확화

- **auto-review v2.0 — 3계층 팀 구조 개편** (도구/문서 개선, 프레임워크 버전 변경 없음)
  - auto-review 플러그인 구조 정립: auto-review.md 오케스트레이터 → 7 reviewer agents
  - 리뷰어 자율성 원칙 명시 (12 에이전트 파일 갱신)
  - full mode 리뷰 이슈 41건 수정 (코드 5건 + docs/README 5건 + docs 경로/체크박스 31건)
  - CLAUDE.md 빌드 명령어 + 에이전트 작업 규칙 추가
  - v0.5 백로그 문서 작성

- **v0.4.5 — 코어 메모리 아키텍처 + 어댑터 개선**
  - 코어 메모리 아키텍처: BumpAllocator (요청 수명) + ArenaAllocator (트랜잭션 수명) + SlabPool→SlabAllocator 리네임
  - C++20 concepts: CoreAllocator/Freeable/Resettable concept, PoolLike concept (CRTP ConnectionPool 제거)
  - Redis: RedisPool→RedisMultiplexer (코어당 고정 커넥션 + 코루틴 파이프라이닝), RedisReply wrapper
  - PG: PgTransaction RAII 가드, PgConnection prepared statement + BumpAllocator 주입
  - CoreMetrics atomic 카운터 + rate-limited 로깅, TOML 설정 스키마 확장
  - 45 단위 테스트 + 4 통합 테스트, Auto-review 2 rounds Clean

- **v0.4 — 외부 어댑터** (PR #15 merged)
  - 공통 추상화: AdapterBase CRTP + PoolLike concept + AdapterInterface 타입 소거
  - Kafka 어댑터: librdkafka Producer/Consumer + Asio 통합
  - Redis 어댑터: hiredis fd → Asio 직접 등록 (HiredisAsioAdapter) + 코루틴 브릿지
  - PostgreSQL 어댑터: libpq async → Asio + PgPool lazy connect + PgBouncer 전제
  - Server 통합: add_adapter API + Graceful Shutdown 순서 보장
  - 통합 테스트 인프라: docker-compose (Kafka/Redis/PG/PgBouncer) + CMake option

- **v0.3 — 코어 성능 완성** (PR #10 merged)
  - Tier 0: Google Benchmark 벤치마크 인프라 (micro 7개 + integration 4개)
  - Tier 0.5: 에러 타입 통일 (DispatchError/QueueError → ErrorCode 단일 채널, Result<T> 도입)
  - Tier 1: drain/tick 분리, Cross-Core Message Passing 인프라, MessageDispatcher unordered_flat_map, zero-copy dispatch
  - Tier 1.5: E2E echo 부하 테스터 + JSON before/after 비교 도구
  - Tier 2: intrusive_ptr 전환, Session SlabPool 할당, sessions_/timer_to_session_ unordered_flat_map
  - Tier 2.5: 벤치마크 시각화 (matplotlib) + PDF 보고서 (ReportLab) 파이프라인
  - Tier 3: Server/ConnectionHandler 분리, SO_REUSEPORT per-core acceptor, io_uring CMake 옵션, SlabPool auto-grow

- **v0.2 — 개발 인프라** (PR #1 merged)
  - TOML 설정 시스템 (tomlplusplus)
  - spdlog 구조화 로깅
  - Graceful shutdown (시그널 핸들링 + drain 타임아웃)
  - GitHub Actions CI (GCC debug/asan/tsan + MSVC, 5개 잡 병렬)
  - 빌드 환경 개선 (.gitattributes, Docker CI, 사전 체크 공용 헬퍼)

- **v0.1 — 코어 프레임워크 기초**
  - Boost.Asio 코루틴 기반 TCP 서버/클라이언트
  - 커스텀 프레임 프로토콜 (Length-prefixed binary frame)
  - CoreEngine 멀티코어 아키텍처 (코어별 독립 io_context + 크로스코어 메시징)
  - FlatBuffers 직렬화, RingBuffer, MessageDispatcher
  - 서비스 레지스트리 + 파이프라인 체인
