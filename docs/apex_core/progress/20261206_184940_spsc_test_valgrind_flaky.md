# test_spsc_queue Valgrind 간헐 실패 수정

- **PR**: #228
- **백로그**: BACKLOG-278 (연관: BACKLOG-267, 268)
- **브랜치**: bugfix/spsc-test-valgrind-flaky

## 문제

Nightly Valgrind(run 47585008443, cd14fa8)의 valgrind-unit에서 `SpscQueueTest.CancelWaitingProducer_AbortsAllWaiters`가 실패했다.

```
test_spsc_queue.cpp:379: Expected equality of these values:
  aborted  Which is: 1
  2
```

같은 커밋의 앞선 두 실행(스케줄 1회, 수동 1회)은 통과했다. 간헐 실패다.

## 원인

단일 스레드 대기 테스트들이 `io_ctx_.run_for(10ms)`를 "준비된 핸들러가 다 돌았다"는 뜻으로 썼다. `run_for`는 핸들러를 하나 처리할 때마다 마감을 확인한다. Valgrind에서 첫 핸들러가 10ms를 넘기면 나머지를 남긴 채 돌아온다.

이 테스트에서는 둘 중 하나가 일어났다. 두 번째 대기자가 등록되기 전에 `cancel_waiting_producer()`가 불렸거나, 취소 후 post된 abort 핸들러 둘 중 하나만 실행됐다. 어느 쪽이든 결과는 `aborted == 1`이다. `SpscQueue` 구현(BACKLOG-267, 268)의 문제는 아니다.

## 수정

`SpscQueue`의 대기·깨우기·취소는 모두 `post`된 핸들러이고 타이머가 없다. 그래서 시간 대신 실행할 일이 남았는지로 기다리면 된다.

- 픽스처에 `run_ready()` 추가: `io_ctx_.restart(); io_ctx_.poll();`. `poll()`은 실행 중에 새로 post된 핸들러까지 준비된 것이 없을 때까지 돌리고, 벽시계 시간과 무관하다
- 단일 스레드 대기 테스트 7개의 `run_for(10ms)` 13곳을 `run_ready()`로 교체
- 스레드를 쓰는 `AwaitEnqueue_NoLostWakeupWithSignaledConsumer`는 30초 마감으로 `run_for(20ms)`를 반복하므로 그대로 둔다

`run_for(10ms)` 패턴은 저장소 테스트 중 이 파일에만 있었다.

## 검증

- 로컬 debug 빌드 + 단위 테스트 102개(ctest, e2e 제외) 통과
- clang-format 21.1.8(CI와 같은 버전) `--dry-run --Werror` 통과
- 브랜치에서 Nightly Valgrind `unit-only` 수동 실행(run 47635407966): 102개 통과, `test_spsc_queue` 12.14초
