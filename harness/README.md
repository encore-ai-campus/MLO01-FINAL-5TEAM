# 하네스

AI 에이전트가 지킬 규칙과, 그 규칙을 기계로 확인하는 검사를 모은 곳이다.

## 1. 어디에 무엇이 있나

| 무엇 | 위치 |
|---|---|
| 공통 규칙 | `harness/AGENTS.md` |
| 팀 맥락(최근 결정, 반복 실수) | `harness/context.md` |
| 폴더 규칙, 검사·테스트 명령 | 각 폴더 `AGENTS.md`. 같은 폴더의 `CLAUDE.md`가 Claude Code용으로 이 파일을 불러온다 |
| Antigravity용 규칙 | `.agents/rules/`. 공통 규칙과 팀 맥락은 항상, 폴더 규칙은 그 폴더 파일을 다룰 때 원본을 불러온다(경로 조건 방식은 동작하지 않아 에이전트 판단 방식을 씀). 내용은 원본에서만 고친다 |
| 코드 모양 기준값, 계층 규칙 | 각 폴더 `ruff.toml` |
| 기존 위반 목록(함수별) | `harness/baselines/` |
| 계층·코드 모양 검사 | `python harness/ruff_baseline.py check <폴더>` (저장소 루트에서) |
| ML 추천 동작 보존 검사, 품질 변경 보고서 | `python harness/ml_quality/check.py check`, `report` (저장소 루트에서) |
| 검사 시험 | `python -m pytest harness/tests` (저장소 루트에서) |
| 역할 지시(백엔드, 데이터, ML, 인프라, 테스트) | `harness/roles/` |
| 태스크·PR 틀 | `harness/templates/` |

## 2. 고칠 때

| 바꾸려는 것 | 고칠 곳 |
|---|---|
| 모든 작업 공통 규칙 | `harness/AGENTS.md` |
| 한 폴더의 구조·명령 | 그 폴더 `AGENTS.md` |
| 기준값, 계산·연결 파일 구분 | 그 폴더 `ruff.toml` |
| 기존 위반 목록 | `python harness/ruff_baseline.py freeze <폴더>` 뒤 PR로 검토 |

규칙을 추가할 때는 그 규칙을 확인하는 검사도 함께 추가한다. 검사를 만들 수 없는 규칙은 검수 체크리스트(`harness/templates/pr.md`)에 넣는다.

## 3. 적용 범위

| 폴더 | 코드 모양 검사 | 계층 검사 |
|---|---|---|
| `web/recommendation_api` | 건다 | 건다 |
| `data-pipeline`, `ml`, `mlops` | 건다 | 걸지 않는다 |

계층 규칙은 서비스 코드에만 건다. 데이터 처리 작업과 학습 코드는 처리 엔진의 틀을 따르기 때문이다. 폴더를 더 넓힐 때는 그 폴더에 `ruff.toml`과 `AGENTS.md`를 만들고 기존 위반 목록을 얼린다.
