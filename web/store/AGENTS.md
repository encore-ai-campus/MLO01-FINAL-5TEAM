# 상점 앱 (web/store)

작업 전에 공통 규칙 `harness/AGENTS.md`와 팀 맥락 `harness/context.md`를 먼저 읽고 따른다. 이 파일은 그 위에 이 폴더의 명령과 규칙을 더한다.

## 1. 구조

- Django 앱이다. 상품 목록·상세·장바구니·구매 화면(`storefront.py`, `views.py`), 추천 목록 요청(`recommendations.py`), 화면 행동·반응 기록(`screen_events.py`, `screen_feedback.py`, `screen_reflection.py`), 데이터 모델(`models.py`)이 있다.
- 장바구니 워커: `management/commands/run_cart_worker.py`
- DB 변경 파일: `migrations/`. 화면 틀은 `web/templates/`, 정적 파일은 `web/static/`, 화면 쪽 JavaScript 시험은 `web/tests/`에 있다.
- 테스트 파일은 `test_*.py`로 이 폴더에 둔다.

## 2. 명령

- 코드 모양 검사(저장소 루트에서): `python $HARNESS_HOME/harness/ruff_baseline.py check web/store`
- 테스트(`web` 폴더에서): `python manage.py test store`. 환경 변수 `DJANGO_SECRET_KEY`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`가 필요하다(`web/.env.example`에는 `POSTGRES_DB`, `POSTGRES_USER`가 없다). 운영 DB가 아니라 `web/README.md`의 격리 PostgreSQL 절차로 돌린다.

## 3. 이 폴더의 규칙

- 이미 있는 `migrations/` 파일은 고치지 않는다. DB를 바꿀 때는 새 번호의 파일을 더하고, 기존 데이터 이관이 있으면 멈추고 보고한다.
- 비밀값은 코드에 쓰지 않는다. 실제 서비스(Redis, PostgreSQL, 추천 API) 호출은 하지 않고, 시험에서는 가짜로 바꾼다.
- 계층 규칙은 이 폴더에 걸지 않는다. 코드 모양 기준만 건다.
