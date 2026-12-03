# 추천 순위 재생

저장소 최상위에서 실행한다. 기존 데이터 파이프라인을 의존 경로에 추가하고, 입력 이벤트 DB와 동반 명세는 읽기 전용으로 사용한다. 상품 관계 테이블 재현 캐시는 지정한 결과 폴더에 저장된다.

```powershell
$pipeline = (Resolve-Path ./data-pipeline).Path
$env:PYTHONPATH = (@($pipeline, $env:PYTHONPATH) | Where-Object { $_ }) -join [IO.Path]::PathSeparator
```

Linux에서는 `export PYTHONPATH="$PWD/data-pipeline${PYTHONPATH:+:$PYTHONPATH}"`으로 지정한다. 두 명령 모두 이미 설정한 Python 패키지 경로를 보존한다.

같은 요청에서 기본 규칙순과 LightGBM 결합 순위를 확인할 수 있다. 결합 순위는 장바구니·최근 관심 상품을 먼저 배치하고, 남은 후보를 모델 점수 내림차순과 상품 ID 오름차순으로 정렬한다.

```text
python -m ml.rec_model.ranking_replay --events <이벤트DB> --sample team --output <결과폴더> --event-id <행동번호> --availability-receipt <관계표준비기록JSON>
python -m ml.rec_model.ranking_replay --events <이벤트DB> --sample team --output <결과폴더> --event-id <행동번호> --ranking hybrid --model-config <모델설정JSON> --availability-receipt <관계표및모델준비기록JSON>
```

기본은 규칙순이다. 모델 설정 파일이 있어도 `--ranking hybrid`를 명시한 재생에서만 결합 순위를 사용한다.

팀 재생의 준비 기록 JSON에는 규칙순이면 `relation`을, 결합 순위면 `relation`과 `ranker`를 넣는다. 각 항목에 실제 파일의 `sha256`, 당시 적재 또는 등록 기록 번호 `record_id`, 시간대가 포함된 초 단위 `ready_at_utc`를 기록한다. 상품 관계 테이블 마감 또는 모델 검증 종료 시각 ≤ 준비 완료 시각 < 요청 시각이어야 한다. 이 조건을 벗어나거나 체크섬이 다르면 해당 자료로 추천하지 않고 재생을 중단한다. `--sample local`에서 준비 기록을 생략한 재현에는 `readiness.status=unverified`가 남는다.

모델 설정 JSON에는 `evaluation.sample`, `evaluation.report_file`, `ranking.model_file`, `ranking.model_sha256`이 필요하다. 모델과 보고서의 상대 경로는 설정 파일의 폴더가 기준이다. 보고서에서 입력 명세 SHA-256, 검증 종료 시각, 모델 SHA-256을 확인하고 모델 입력 18개의 순서를 검사한다. 실제 모델과 보고서는 팀의 모델 전달 경로에서 받는다.

## 시험

저장소 최상위에서 위의 `PYTHONPATH` 설정을 적용한 후 다음 세 시험을 실행한다.

```text
python -B -m unittest discover -s ml/rec_model/tests
python -B -m unittest discover -s ml/rec_model/evaluation/tests
python -B -m unittest discover -s data-pipeline/tests
```

가상 이벤트와 상품 관계 테이블, 고정 모델 점수로 학습·순위·평가를 검증한다. 기존 데이터 파이프라인은 회귀 시험으로 대조한다. 실제 팀 PostgreSQL 적재 및 API 연결은 후속 시험이다.

## 추천 LightGBM 학습

저장소 최상위에서 위의 `PYTHONPATH` 설정을 적용한 뒤 실행한다. 입력은 닫혀 있는 SQLite 이벤트 사본과 같은 이름의 `.manifest.json`이다. 팀 입력은 공용 2% 명세·사용자 명단과 연결된 이벤트 사본을 사용한다. 가상 표본만 실행할 때는 `--sample local`을 지정하고 `--sample-manifest`를 생략한다.

```text
python -B -m ml.rec_model.ranking_training --events events.sqlite --sample team --sample-manifest manifest.json --output trial-ranker
```

- 2019년 10월 8일 00:00 UTC부터 25일 00:00 직전까지 학습하고, 25일부터 11월 1일 00:00 직전까지 검증한다. 조회·장바구니에서 요청을 만들고 관측이 완료된 같은 세션의 요청 이후 구매를 정답으로 쓴다.
- 원본을 읽기 전용으로 사용한다. 가격 0은 모델 상태에 넣기 전에 결측으로 바꾼다. 동일한 후보 생성 함수로 요청마다 입력 18개를 정해진 순서와 `float32` 형식으로 만들고 LightGBM에 전달한다.
- 새 결과 디렉터리에 `ranker.txt`, `policy.json`, `price-model.json`을 저장한다. 모델은 UTF-8로 저장하고 읽으며 출력 경로에 한글과 공백을 사용할 수 있다. 명세에는 입력 표본·정책·기간·모델 체크섬이 들어간다. 저장 모델을 다시 읽어 검증 점수가 같은지 확인한 뒤 결과를 남긴다.
- `input_code_sources`는 가격 처리와 공용 입력 계산·후보 생성·재생에 쓰인 소스별 SHA-256이다. 줄바꿈 형식과 경로를 제외한 소스 버전을 `input_code_version`으로 기록한다.
- 여기서 만드는 모델은 학습 검증용이다. 실제 API에서 새 가격 처리와 모델 묶음을 적용하는 작업은 후속 연동에서 확인한다.

## 177번 공식 인계 자료 학습 준비

170번 인계 ZIP의 요청을 고정하고, 공식 2% 명단·10월 원본·정답·상품 관계 테이블 시점을 검사한다. 인계 파일을 수정하거나 사용자를 다시 뽑지 않는다. 같은 요청을 `inference.request_team_candidates`로 재구성한 뒤 공식 인계 표의 후보 ID·순서·입력 18개·구매 정답과 전부 일치할 때 학습한다. 입력 검사 결과의 `official_handoff_parity`는 일치 여부를 기록한다. 인계 표만 검사한 경우에는 `null`이다.

`ranking_training`의 기존 이벤트 DB 명령은 유지된다. 인계 자료 검사는 다음 명령으로 실행하며 모델을 학습하거나 저장하지 않는다. `--sample-manifest`는 데이터 담당이 제공한 공식 표본 명세, `--sample-identity`는 그 명세와 연결한 버전·사용자 명단이다. `--events`는 같은 공식 원본의 닫힌 로컬 이벤트 사본이며 실제 서비스 DB가 아니다.

```text
python -B -m ml.rec_model.ranking_training --handoff-zip <170번ZIP> --sample team --sample-manifest <공식표본명세JSON> --sample-identity <버전명단JSON> --events <공식10월이벤트사본> --interest-batches <배치사용가능시각JSON> --check-only
```

배치 시각 JSON은 `[{"cutoff": 1570665600, "available_at": 1570665600}]` 같은 배열이다. `cutoff`는 전날까지 자료가 포함되는 UTC 자정의 초 값이고, `available_at`은 실제로 읽을 수 있게 된 시각이다. 예시 시각을 실제 기록 대신 쓰지 않는다. 요청보다 먼저 사용 가능했던 배치만 쓴다. 배치 내 최신 20개와 조건을 충족하는 추가 최대 10개를 먼저 고른 뒤 현재 세션 몫을 빼며, 빠진 자리는 다시 채우지 않는다. 미반영된 전날·당일 다른 세션 행동을 합친 뒤 30개로 다시 자르지 않는다.

학습 승인을 받은 뒤 같은 명령의 `--check-only`를 `--output <새결과폴더>`로 바꾼다. 실행 소스가 추적된 Git HEAD와 일치하지 않으면 학습 전에 중단한다. 설정은 실제 읽은 내용과 `policy.json`의 SHA-256으로 기록한다. 데이터 담당·인프라 소스는 수정하지 않고 기존 읽기 인터페이스를 사용한다.

출력은 `ranker.txt`, `policy.json`, `price-model.json`, `request-samples.json`이다. 선택 요청 ID 전체와 학습에 쓴 정답이 섞인 그룹 수를 구분한다. 입력 18개는 `float32`이며 가격 0은 결측이다. 저장 후 점수가 같아야 새 결과 폴더가 완성된다. 기존 모델 파일을 덮어쓰지 않는다.

| 기록 | 의미 |
|---|---|
| `training_input` | 공식 표본·인계 ZIP·요청 표·상품 관계 테이블·재구성 자료 체크섬 |
| `training_input.exporter_input_code_version` | 인계 자료 생산자가 기록한 버전. 없으면 미확인으로 유지 |
| `input_route`, `input_code_version`, `input_code_sources` | 새 모델에 실제 적용한 팀 후보 생성·입력 계산 경로와 버전 |
| `training_code`, `code_version` | 실행한 소스별 SHA-256과 실제 Git 커밋 |
| `train_cutoff_at` | 학습·조기 종료 검증과 사용한 상품 관계 테이블에 들어간 마지막 원본 행동 시각의 최댓값 |
| `feature_request_cutoff_at` | 순위 학습에 사용한 마지막 요청 시각. 위 원본 행동 시각과 구분 |
| `team_api` | 로컬 준비 단계에서는 `unverified` |

177번 새 팀 입력 모델은 `ranking_replay.load_team_ranker`로 읽어 175번 `inference.rank_team_request`에 전달한다. 호출자는 같은 표본의 세션 행동·이전 세션 집계·구매 이력·준비된 상품 관계 테이블을 전달하고 실제 사용 버전을 기록한다. 이 학습 경로의 입력 버전에는 팀 공용 관심 계산과 카테고리 처리 코드도 포함된다. 12월 재생 명령에서 `--category-reference`를 주면 PR #141의 10·11월 카테고리 참조와 체크섬 기록을 사용한다. 177번 10월 학습표 검사에는 이 참조를 쓰지 않는다.

```python
from ml.rec_model.ranking_replay import load_team_ranker
policy, booster, receipt = load_team_ranker(model_folder, request_time_utc_seconds,
                                           expected_sample=official_sample_identity)
```

220번 후속 평가도 `ml.rec_model.lineage.validate_bundle_lineage`와 같은 로더를 사용한다. 입력 코드 버전, 가격 처리, 피처 순서, 표본, 모델·정책·요청 ID 체크섬이 맞지 않으면 실패한다. 이전 모델의 버전을 새 코드의 값으로 고쳐서 통과시키지 않는다. 실제 팀 API·등록·배포 검증은 별도이며 이 준비 검사에 포함되지 않는다.

```text
python -B -m unittest ml.rec_model.tests.test_handoff_training ml.rec_model.tests.test_team_training_parity ml.rec_model.tests.test_ranking_training
```

`label_cutoff_at`은 순위 학습에 허용한 정답 확정 시각의 상한이며 현재 `2019-10-25T00:00:00+00:00`이다. 마지막 행동 시각이나 마지막 요청 시각이 아니다. 기존 170번 검사대로 마지막 행동 후 30분 1초가 지난 시각이 이 상한과 같으면 허용하고, 상한을 넘으면 거부한다. 검증 구간에는 별도 종료 경계인 11/01 00:00 UTC를 적용한다. 기존 입력·정답 선정과 학습 계산은 변경하지 않았다.

새 추천 묶음의 로딩·평가·등록 전 검사는 `label_cutoff_at` 누락, UTC가 아닌 시각, 인계 학습 구간과 다른 상한, 이전 필드와의 충돌, 마감 뒤에 확정되는 학습 정답을 거부한다. 이는 기록 간 일치 검사이며 전자서명이나 작성자 인증을 대신하지 않는다. 기존 저장 모델의 로더는 변경하지 않는다.
