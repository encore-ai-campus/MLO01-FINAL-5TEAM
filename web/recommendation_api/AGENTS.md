# 추천 API

작업 전에 공통 규칙 `harness/AGENTS.md`와 팀 맥락 `harness/context.md`를 먼저 읽고 따른다. 이 파일은 그 위에 이 폴더의 구조와 명령을 더한다.

## 1. 파일 무리

| 무리 | 파일 |
|---|---|
| 계산 파일 | `fallback_popularity.py`, `online_ranking.py`, `ranking_input_version.py`, `request_bundle.py`, `serving_tasks.py` |
| 연결 파일 | 그 밖의 파일. 목록은 `ruff.toml`의 `per-file-ignores` |

- 연결 파일 목록에 없는 새 파일은 하위 폴더에 있어도 계산 파일로 검사된다.
- 서비스 이미지에 들어가지 않는 부하 측정·시험 보조 파일(`load_probe.py` 등)도 외부 연결을 다루므로 연결 파일 목록에 넣는다.
- 같은 폴더 파일은 `import feature_store`처럼 모듈 이름으로 부른다. 상대 import(`from . import`)는 쓰지 않는다.
- 연결 파일을 새로 만들어야 하면 멈추고 보고한다. 목록은 사람이 고친다.

## 2. 명령

명령마다 괄호에 실행 위치를 적었다.

- 계층·코드 모양 검사(저장소 루트에서): `python $HARNESS_HOME/harness/ruff_baseline.py check web/recommendation_api`
- 테스트(`web/recommendation_api` 폴더에서): `python -m pytest -q`

## 3. 이 폴더의 규칙

- 테스트 파일은 `test_*.py`로 이 폴더에 둔다.
- 추천을 만들 수 없을 때는 빈 목록 대신 대체 인기 목록을 쓴다.
