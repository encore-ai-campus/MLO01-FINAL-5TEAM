# 하네스 규칙과 기준 자료

AI 에이전트가 지킬 팀 규칙과, 검사가 비교하는 기준 자료를 둔다. 검사 도구, 설치 안내서, Hermes 설정은 별도의 하네스 저장소에 있다.

## 1. 이 폴더에 있는 것

| 파일 | 내용 |
|---|---|
| `AGENTS.md` | 에이전트 공통 규칙 |
| `context.md` | 팀 맥락(최근 결정, 반복한 실수) |
| `baselines/` | 코드 모양 기존 위반 목록(폴더마다 하나) |
| `ml_quality/sample.json` | ML 동작 보존 검사의 고정 표본 |
| `ml_quality/baseline.json` | 고정 표본의 기준 추천 결과 |
| `min-harness-version.txt` | PR 확인이 받아들이는 최소 하네스 판 |

폴더별 규칙은 각 폴더의 `AGENTS.md`에 있다.

## 2. 검사는 push 직전에 PC에서 돈다

1. **push 직전 훅이 전부 검사**
   - 비밀값 점검, 하네스 검사(규칙 파일, 코드 모양·계층, ML 동작 보존), 에이전트 규칙, 바뀐 폴더의 테스트를 돌린다.
   - 폴더 테스트는 Docker 안에서 GitHub 검사와 같은 조건(파이썬 3.12, Java 17, PostgreSQL 16)으로 돈다.
2. **통과하면 커밋에 표시**
   - 통과한 커밋에 GitHub 커밋 상태 `harness/local`이 붙는다. 설명에 하네스 판이 적힌다.
3. **PR은 표시만 확인**
   - "하네스 통과 확인" 워크플로가 PR 마지막 커밋의 표시와 하네스 판을 본다.
   - GitHub 화면에서 만든 커밋은 표시가 없어 실패한다. 담당자 PC에서 `python <하네스 저장소>/precheck.py --mark`를 돌린 뒤 검사를 다시 실행한다.

## 3. 바꿀 때

1. **기존 위반 목록 갱신**
   - 하네스 저장소의 `ruff_baseline.py freeze <폴더>`로 다시 만든다. PM 승인을 받는다.
2. **최소 하네스 판 올리기**
   - 하네스 저장소에 새 판을 낸 뒤 `min-harness-version.txt`를 그 판으로 고치는 PR을 올린다.
   - 병합 뒤에는 옛 판으로 검사한 커밋의 PR이 실패하므로 팀원에게 하네스 저장소 `git pull`을 알린다.
3. **규칙과 맥락**
   - `AGENTS.md`, `context.md`, 폴더 `AGENTS.md`를 고치는 PR은 PM 승인을 받는다(CODEOWNERS).
