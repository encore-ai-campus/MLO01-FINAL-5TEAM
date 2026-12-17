# 인프라 (infra)

작업 전에 공통 규칙 `harness/AGENTS.md`와 팀 맥락 `harness/context.md`를 먼저 읽고 따른다. 이 파일은 그 위에 이 폴더의 명령과 규칙을 더한다.

## 1. 구조

- `infra/srcs/kubernetes/`: 쿠버네티스 설정. `backend`, `frontend`(서비스 배포·확장), `airflow`(학습 작업), `ci-cd`(Jenkins 파이프라인, Argo CD 앱, 이미지 확인 스크립트).
- `infra/srcs/support/compatibility/`: 호환성 확인용 이미지 설정.
- 파이썬 파일은 CI 확인용 3개뿐이다: `infra/srcs/kubernetes/ci-cd/backend/check-image-http.py`, `infra/srcs/kubernetes/ci-cd/frontend/test_storefront_ci.py`, `infra/srcs/kubernetes/ci-cd/frontend/browser/test_storefront_browser.py`.

## 2. 명령

- 코드 모양 검사(저장소 루트에서): `python $HARNESS_HOME/harness/ruff_baseline.py check infra`
- CI 시험은 Jenkins가 돌린다(`infra/srcs/kubernetes/ci-cd/backend/Jenkinsfile`, `infra/srcs/kubernetes/ci-cd/frontend/Jenkinsfile`, `infra/srcs/kubernetes/ci-cd/ml/Jenkinsfile`). 로컬에서는 실행하지 않는다.

## 3. 이 폴더의 규칙

- 배포, 클러스터 적용(`kubectl apply` 등), 이미지 올리기, 실제 서비스 호출은 하지 않는다. 설정 파일 작성까지만 한다.
- 비밀값은 설정 파일에 쓰지 않는다. 비밀값은 쿠버네티스 비밀 객체(Secret)를 참조하는 방식만 쓴다.
- 이미지 주소와 해시, 복제본 수, 자원 한도는 운영 설정이다. 바꾸기 전에 멈추고 보고한다.
- 계층 규칙은 이 폴더에 걸지 않는다. 코드 모양 기준만 건다.
