# helm-validation 복구 — Bitnami 이미지를 bitnamilegacy로 교체

- **PR**: #226
- **백로그**: BACKLOG-273 (후속: BACKLOG-274, 275)
- **브랜치**: bugfix/helm-bitnami-legacy-images

## 문제

main CI(b30ddaf) helm-validation에서 인프라 release가 7분 타임아웃으로 실패했다. 인프라 Pod 7개(kafka, postgresql, pgbouncer, redis 4개)가 모두 `ImagePullBackOff`였고 원인은 `NotFound`다. BACKLOG-216에서 Docker Hub 삭제를 피해 옮긴 `public.ecr.aws/bitnami`의 버전 태그가 모두 사라졌다(저장소 404). main CI가 3월 28일 이후 처음 돌면서 드러났고, 여파로 deploy·release-tag도 건너뛰었다.

로컬 `docker-compose.yml`의 `bitnami/pgbouncer:1.25.1`도 같은 이유로 받을 수 없었다. smoke·e2e compose는 pgbouncer를 쓰지 않아 CI에 걸리지 않았다.

## 수정

| 대상 | 이전 | 이후 |
|------|------|------|
| kafka, redis ×4, postgresql (`values.yaml`) | `public.ecr.aws` + chart 기본 저장소 | `docker.io` + `bitnamilegacy/*`, 태그는 chart 기본값 |
| pgbouncer (`charts/pgbouncer/values.yaml`, `docker-compose.yml`) | `1.25.1` | `bitnamilegacy/pgbouncer:1.24.1-debian-12-r10` |

bitnamilegacy에는 kafka·redis·postgresql의 같은 태그가 남아 있고, pgbouncer는 1.24.1까지만 있다. pgbouncer env 인터페이스(`POSTGRESQL_*`, `PGBOUNCER_*`)는 1.23.1(#85)과 1.25.1에서 같았다.

## 검증

- helm v4.3.2(CI와 같은 버전)로 `dependency update` → `template`. 인프라 release 이미지가 모두 `docker.io/bitnamilegacy/*`와 `busybox:1.37`로 렌더링. 의존성 버전은 Chart.lock과 같음(kafka 32.4.3, redis 21.2.14, postgresql 16.7.27)
- Docker Hub registry API로 5개 이미지 존재와 linux/amd64 포함 확인
- helm-validation은 main에서만 돌아, 실제 배포 검증은 머지 후 main CI

## 영향 범위

- 로컬 minikube와 compose(pgbouncer)만 해당. `values-prod.yaml`은 인프라를 모두 끈다
- legacy는 갱신되지 않는 동결 이미지다. chart 버전을 올릴 때는 새 태그가 legacy에 있는지 먼저 확인 (차트 CLAUDE.md §5)

## 작업 중 확인한 것

- `helm lint .`이 main에서도 `chart metadata is missing these dependencies: apex-common`으로 실패한다. CI는 lint를 돌리지 않는다 → BACKLOG-275
- 이 머신에서 git credential manager가 비대화형으로 자격 증명을 얻지 못해, 저장소 로컬 설정에서 `gh auth git-credential`을 credential helper로 쓴다
