# CI 트리거 보강 — Helm 차트 변경과 수동 실행도 전체 파이프라인

- **PR**: #227
- **백로그**: BACKLOG-276 (연관: BACKLOG-273)
- **브랜치**: bugfix/ci-helm-chart-trigger

## 문제

BACKLOG-273(#226)은 Helm values만 바꿨다. main CI(bb31324)는 success였지만 `changes` 외 모든 잡이 스킵돼 helm-validation이 돌지 않았다.

- `changes` 잡의 `source` 필터에 `apex_infra/k8s/**`가 없다. helm-validation·deploy는 build → bake-services 성공이 전제라 차트만 바뀐 커밋은 통째로 스킵된다
- `workflow_dispatch`로 다시 돌려도 소용없다. paths-filter는 push가 아닌 이벤트에서 기준 브랜치(main)와의 merge-base를 쓰는데, main에서 실행하면 자기 자신과 비교해 늘 변경 없음이다

결과적으로 차트 수정을 main에서 검증할 수단도, 레지스트리 같은 외부 의존이 깨졌을 때 다시 확인할 수단도 없었다.

## 수정

`.github/workflows/ci.yml` `changes` 잡:

- `source` 필터에 `apex_infra/k8s/**` 추가 → 차트 변경 시 build부터 helm-validation·deploy·release-tag까지 전체 실행
- 출력 `source`·`go`를 `workflow_dispatch`면 `true`로 고정 → 수동 실행은 늘 전체 실행

문서: cicd_guide §3 path filter 표·설명, release-tag 실행 조건, helm-validation ImagePullBackOff 트러블슈팅, `.github/CLAUDE.md`.

## 검증

- PyYAML로 파싱해 `changes` 출력 식과 필터 목록 확인
- actionlint v1.7.12: 이번 변경에 대한 지적 없음
- 이 PR이 `.github/workflows/**`를 바꾸므로 머지 후 main CI가 전체 파이프라인을 돌린다. 이때 BACKLOG-273의 bitnamilegacy 이미지로 helm-validation이 실제 배포 검증된다

## 영향 범위

- 차트만 바꾼 PR·push도 빌드 매트릭스 전체를 돈다. 차트 변경은 드물어 비용은 작다
- `apex_infra/k8s/**` 아래 `.md`만 바뀐 경우는 워크플로 `paths-ignore`가 먼저 걸러 CI가 뜨지 않는다

## 작업 중 확인한 것

- actionlint가 `actions/cache@v4`의 `save-always`(175, 379행) deprecated를 지적했다. 이번 변경과 무관해 BACKLOG-277로 등록
