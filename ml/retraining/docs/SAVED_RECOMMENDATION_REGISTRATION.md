# 저장 추천 평가 결과의 등록 연결

완료된 추천 평가 결과를 원 학습 증빙과 대조해 기존 등록 함수에 연결한다. 모델을 다시 학습하거나 평가 점수를 다시 계산하지 않는다. 등록 뒤 서비스 검수·게시·복구는 기존 공용 절차를 사용한다.

## 세 코드 버전

| 값 | 의미 |
|---|---|
| `training_code_version` | 원 요청·저장 모델 학습 기록의 커밋. 등록 필수 태그 `code_version`에도 이 값을 유지 |
| `evaluation_code_version` | 성공한 평가의 실행 기록과 당시 코드 증빙에 적힌 커밋 |
| `registration_code_version` | 이번 등록 입력 준비·호출을 수행하는 실제 이미지 또는 Git 체크아웃의 커밋 |

세 값을 같게 만들기 위해 원본을 고치지 않는다. 학습·평가 기록과 입력·모델·평가 출력의 원본 SHA-256을 각각 확인하고, 현재 실행 소스는 별도 코드 증빙 및 실제 이미지 커밋과 맞춘다. 일반 학습의 이미지/학습 커밋 일치 검사는 유지한다.

## 입력과 거부 조건

명세는 완료된 평가 재개 명세, `evaluation-execution.json`, `comparison.json`의 절대 경로와 SHA-256을 고정한다. 원 명세의 학습 산출물·사용자 표본·입력 명세, 입력 18개와 가격 0 결측 정책, 후보 ID·배포 버전, 평가 요청 수·정답 수·순서와 네 비교 파일을 대조한다. 평가 당시 코드 증빙과 현재 등록 실행 코드 증빙은 별도로 확인한다.

실패·미완료 평가, `keep`·`defer`, 다른 요청·후보·판정 설정, 바뀐 원본·비교 결과·코드·명세는 등록 입력 준비 전에 거부한다. 평가를 재실행하거나 검사를 생략해 등록을 강행하지 않는다. 같은 원본과 같은 등록 증빙의 재시도는 기존 불변 기록과 대조한다.

## 준비·사전 검사

기존 워커 의존성과 `PYTHONPATH=.:data-pipeline`을 사용한다. 값은 실제 실행 환경의 경로·원본 SHA-256으로 지정한다. 아래 명령은 등록이나 서비스 전환을 수행하지 않는다.

```bash
python -m ml.retraining.saved_registration prepare \
  --evaluation-spec "$EVALUATION_SPEC" --evaluation-spec-sha256 "$EVALUATION_SPEC_SHA256" \
  --evaluation-execution "$EVALUATION_EXECUTION" --evaluation-execution-sha256 "$EXECUTION_SHA256" \
  --comparison "$COMPARISON" --comparison-sha256 "$COMPARISON_SHA256" \
  --output "$REGISTRATION_DRAFT"

python -m ml.retraining.saved_evaluation code-receipt \
  --source-root "$CHECKOUT_ROOT" --output "$REGISTRATION_CODE_RECEIPT"

python -m ml.retraining.saved_registration bind-code \
  --spec "$REGISTRATION_DRAFT" --sha256 "$DRAFT_SHA256" \
  --code-receipt "$REGISTRATION_CODE_RECEIPT" --code-receipt-sha256 "$CODE_RECEIPT_SHA256" \
  --output "$REGISTRATION_SPEC"

python -m ml.retraining.saved_registration check \
  --spec "$REGISTRATION_SPEC" --sha256 "$REGISTRATION_SPEC_SHA256"
```

코드 증빙은 실제 커밋과 실행 소스가 같을 때만 발급된다. 공통 코드 증빙 형식을 재사용하지만 이번 파일은 등록 실행용이다. 과거 평가의 코드 증빙을 현재 등록 실행 증빙으로 대신하지 않는다. `ML_RECOMMENDATION_INPUT_FACTORY`·`ML_RETRAINING_OUTPUT_ROOT`는 기존 값이며 어댑터의 명세도 원 평가 명세와 같아야 한다.

`check`는 원본·평가·현재 코드·기존 입력 관문을 검증한다. 등록 묶음·등록 이력·별칭·현재 파일을 만들거나 바꾸지 않는다. 실제 MLflow 등록·S3 쓰기·DB 권한 통과를 대신 증명하지 않는다.

## 공용 작업자 연결

| 환경변수 | 값 |
|---|---|
| `ML_RECOMMENDATION_REGISTRATION_RESUME_SPEC` | 현재 등록 실행 코드 증빙이 연결된 새 명세 경로 |
| `ML_RECOMMENDATION_REGISTRATION_RESUME_SHA256` | 그 파일의 원본 SHA-256 |

두 값은 해당 실행의 등록·적용 작업에만 기존 운영 기능으로 전달한다. 둘 중 하나만 있거나 평가 재개 환경변수와 함께 있으면 거부한다. 미설정이면 기존 경로를 유지하며 공용 DAG는 수정하지 않는다. 저장 등록 모드에서는 `compare`는 검증한 결과만 반환하고, `register_candidate`·`live_feature_version`·`serving_validation_passed`를 사용한다. 교체 후 버전·체크섬이 확인되면 `published_recommendation_passed`로 실제 정상 추천과 순위 방식을 확인한다. 입력 준비·관계표 생성·학습을 호출하면 실패한다.

실제 등록 승인을 받은 뒤 기존 `register_trial`을 사용한다. 등록 묶음의 평가 출처에는 학습·평가·등록 실행 증빙을 남긴다. 원 모델·학습 기록·평가 결과를 덮어쓰지 않고 새 등록 입력만 원 실행의 기존 등록 경로에 추가한다. 서비스 검수·전환·복구에는 각각 실제 증빙과 승인이 필요하다.

## SDK 검수 실행 형식

등록 SDK 검수도 실제 워커와 같이 파일 또는 모듈로 실행한다. `python -c`처럼 주 진입 파일 정보가 없는 검수는 PySpark Connect에서 문서 시험으로 오인될 수 있으므로 일반 등록 환경의 실패 증거로 사용하지 않는다. 같은 이미지의 인라인 실행 실패와 실제 파일의 SDK 조회 성공을 구분한다. 그 차이만으로 패키지 설치·이미지 변경·서비스 설정 변경을 요구하지 않는다.

## 회귀 검수

`tests/test_saved_registration.py`는 임시 시험 자료로 준비·묶음 생성·원본 보존·오류 거부·공통 요청의 null 커밋을 검증한다. 작은 시험 자료의 성능을 통과로 꾸미지 않고 등록 분기 시험에서만 판정 함수를 모의한다. 실제 공식 학습·등록·서비스 전환 결과로 사용하지 않는다. 실제 판정 함수와 자료 부족·유지 조건은 기존 전체 시험을 함께 실행해 검수한다.
