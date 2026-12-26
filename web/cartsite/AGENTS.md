# 상점 서버 설정 (web/cartsite)

작업 전에 공통 규칙 `harness/AGENTS.md`와 팀 맥락 `harness/context.md`를 먼저 읽고 따른다. 이 파일은 그 위에 이 폴더의 명령과 규칙을 더한다.

## 1. 구조

- Django 프로젝트 설정 폴더다. `settings.py`(설정), `urls.py`(주소와 화면 연결), `wsgi.py`(서버 진입점)만 있다.
- 실제 화면과 장바구니 코드는 `web/store`에 있다. 이 폴더에는 업무 코드를 두지 않는다.

## 2. 명령

- 코드 모양 검사(저장소 루트에서): `python $HARNESS_HOME/harness/ruff_baseline.py check web/cartsite`
- 설정 확인(`web` 폴더에서): `python manage.py check`. 환경 변수 `DJANGO_SECRET_KEY`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`가 필요하다. `web/.env.example`에는 `POSTGRES_DB`, `POSTGRES_USER`가 없으므로 따로 지정한다.

## 3. 이 폴더의 규칙

- 비밀값(`DJANGO_SECRET_KEY`, `POSTGRES_PASSWORD` 등)은 코드에 쓰지 않고 환경 변수로만 읽는다. `.env` 파일은 커밋하지 않는다.
- `DEBUG`는 꺼 둔 상태를 유지한다. `DJANGO_TRUST_PROXY_HEADERS`는 신뢰 프록시 뒤에서만 켜므로 기본값을 바꾸지 않는다. 이유는 `web/README.md`에 있다.
- 설정 값을 바꾸면 운영 환경에 영향이 있으므로 멈추고 보고한다.
