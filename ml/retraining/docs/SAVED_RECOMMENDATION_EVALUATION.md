# 저장 추천 모델의 평가 재개

이미 학습한 추천 모델의 원 학습 증빙을 보존하면서 새 평가 코드로 비교만 다시 수행한다. 학습·관계표 적재·등록·서비스 전환은 호출하지 않는다.

## 코드 버전과 원본 보존

`training_code_version`은 원본 `request.json`과 `candidate/training.json`의 학습 커밋이다. 이 값과 원본 파일을 수정하지 않는다. `evaluation_code_version`은 실제 평가 이미지의 커밋이며, 커밋된 소스와 SHA-256이 일치하는 별도 코드 증빙에서 읽는다. 이미지의 `ML_TRAINING_GIT_COMMIT`도 이 새 실행 커밋과 같아야 한다.

학습용 `training_commit` 검사는 유지한다. 평가 중 원 학습 컨텍스트를 읽을 때만, 검증된 원본과 내용이 같은 컨텍스트에 한해 별도의 읽기 범위를 사용한다. 다른 요청·기간·표본·정책·모델이나 변경된 컨텍스트는 거부하며, 범위를 벗어나면 기존 이미지/학습 커밋 일치 검사로 돌아간다. 구매 입력의 일반 검사는 바꾸지 않는다.

원본 모델·학습 기록·선택 명세·관계표·입력 명세의 SHA-256과 후보 입력 코드 버전을 확인한다. 새 결과는 원 실행의 `rec_model/evaluation-resume/<시도 이름>/` 아래 **새 폴더**에만 쓴다. 원본 `candidate/`, `request.json`, 실패 로그·임시 파일과 이전 평가 결과를 덮어쓰지 않는다.

## 준비 명령

명령은 경로·해시를 실제 확인한 값으로 지정한다. 원본 파일과 공식 입력을 읽을 수 있는 환경에서 실행하며 새 학습을 수행하지 않는다.

코드 증빙과 실제 평가는 공용 의존 소스까지 포함한 팀 체크아웃 또는 그 소스로 만든 이미지에서 수행한다. ML 파일만 모아 둔 로컬 폴더는 단독 실행 환경이 아니다. 검수 때는 같은 기준 커밋의 의존 소스를 읽어 연결하며, 다른 카드의 미제출 소스로 대신하지 않는다.

```bash
python -m ml.retraining.saved_evaluation prepare \
  --origin-root "$ORIGIN_ROOT" \
  --input-manifest "$INPUT_MANIFEST" --manifest-sha256 "$INPUT_SHA256" \
  --model-sha256 "$MODEL_SHA256" --training-record-sha256 "$TRAINING_RECORD_SHA256" \
  --output-directory "$EVALUATION_OUTPUT" --plan "$DRAFT_PLAN"
```

이 명령은 원본 모델·학습 기록의 독립 검수 해시를 요구하며 요청 수·정답이 있는 요청 수·요청 순서 해시·평가 소스 해시를 명세에 고정한다. 모델 점수를 계산하거나 결과 폴더를 만들지 않는다.

소스가 Git에 기록된 뒤 **실제 Git 체크아웃**에서 코드 증빙을 만든다. 실행 소스가 HEAD와 다르거나 커밋되지 않은 실행 파일이 있으면 거부한다. 테스트·문서 변경만으로 원 학습 기록을 새 커밋으로 바꾸지 않는다.

```bash
python -m ml.retraining.saved_evaluation code-receipt \
  --source-root "$CHECKOUT_ROOT" --output "$CODE_RECEIPT"
```

코드 증빙을 실행 환경으로 전달할 때 원본 바이트를 유지한다. 실제 전달 경로와 SHA-256으로 아래 명령을 실행해 **새 명세**에 연결한다. 준비 명세의 소스 해시와 코드 증빙이 같아야 한다.

```bash
python -m ml.retraining.saved_evaluation bind-code \
  --spec "$DRAFT_PLAN" --spec-sha256 "$DRAFT_PLAN_SHA256" \
  --code-receipt "$CODE_RECEIPT" --code-receipt-sha256 "$CODE_RECEIPT_SHA256" \
  --output "$BOUND_PLAN"

python -m ml.retraining.saved_evaluation check \
  --spec "$BOUND_PLAN" --sha256 "$BOUND_PLAN_SHA256"
```

`check`는 평가를 실행하지 않는다. 원 모델·파일, 코드 증빙, 기존 공용/모델별 입력 검사, 요청 수·순서, 메모리 상한을 대조한다. 코드 증빙이 없는 준비 명세는 `ml_preflight_passed=false`를 반환한다. 코드 증빙이 있더라도 실제 이미지·소스가 다르면 실패한다. 이 값은 ML 검사 결과이며 파드 예약량·배치 노드의 여유 검토까지 대신하지 않는다(`scheduling_review_required=true`). 준비 명세만으로 실행 승인이 생기지 않는다.

## 공용 Airflow 연결

기존 `ConfiguredWorker`는 추천의 `compare` 호출에서만 다음 두 값을 읽는다. 둘 중 하나만 설정하면 실패한다. 값을 설정하지 않으면 기존 경로를 유지한다. 다른 모델·학습·등록 경로로 연결하지 않는다.

| 환경변수 | 내용 |
|---|---|
| `ML_RECOMMENDATION_EVALUATION_RESUME_SPEC` | 코드 증빙이 연결된 평가 재개 명세의 실행 환경 경로 |
| `ML_RECOMMENDATION_EVALUATION_RESUME_SHA256` | 해당 파일의 원본 SHA-256 |

두 값은 해당 재개 작업에만 임시로 전달하고 작업 후 해제한다. 다른 실행의 추천 비교에 남아 있으면 원 실행·후보 불일치로 중단하므로 공용 기본 설정으로 계속 유지하지 않는다. 실제 전달 방식은 공용 실행 환경의 기존 기능을 사용한다.

기존 DAG 파일은 수정하지 않는다. 실제 재개 승인 후 공용 실행이 겹치지 않는지 확인하고 **원 실행의 추천 `compare`만** 재개한다. 원 실행이 종료 상태라면 기존 Airflow 재개 기능으로 다시 스케줄 가능하게 하되, 원 시작·종료 시각과 실패 로그를 먼저 보존한다. 구매 학습/평가·추천 학습·관계표 적재는 유지하고 등록·적용 4개는 계속 미실행 상태로 둔다. 승인 없이 태스크 상태나 이미지를 변경하지 않는다.

## 메모리 보호와 담당 범위

| 항목 | 담당 | 이 코드가 하는 일 |
|---|---|---|
| 후보·입력의 전량 보관 제거 | ML | 요청 한 쌍씩 생성·검수·기록 |
| 상한 없는 환경의 실행 차단 | ML | Linux cgroup의 유한한 메모리 상한이 읽히지 않으면 평가 전 중단 |
| 평가용 명세·원본/평가 코드 증빙 | ML | 모델·입력·소스 해시와 원 학습/새 평가 커밋 분리 |
| 파드 `requests.memory`·`limits.memory`, 배치 노드의 여유 | 인프라/공용 환경 배포 담당 | 이 ML 코드는 값을 설정하거나 노드를 바꾸지 않음 |
| 공용 이미지·환경변수·Airflow 재개 및 등록/적용 보류 | 공용 환경 운영 담당과 실행자 | 기존 운영 기능 사용; 이 모듈은 DAG·ConfigMap·별칭·현재 버전을 수정하지 않음 |

메모리 예약량은 사용 상한이 아니다. 상한 검사 통과만으로 예약량·노드 여유가 충분하다고 판단하지 않는다. 보완 후 실제 진단과 평가의 메모리를 기록해 자원 설정에 반영해야 하며, 임의의 숫자를 PM의 새 판정 기준으로 추가하지 않는다.

## 결과 검수

새 폴더의 `comparison.json`, 네 비교 파일과 `evaluation/verification.json`, `evaluation-execution.json`을 대조한다. 실행 증빙에는 원 모델 해시·학습 커밋, 실제 평가 커밋·소스 해시, 입력 명세, 시간·메모리와 성공/실패가 함께 남는다. 공용 태스크의 기존 자원 기록은 `code_version`에 원 요청의 학습 커밋, `metadata.image_git_commit`에 실제 새 이미지 커밋을 담으므로 실행 증빙과 함께 읽는다.

평가 구간·후보·정답·입력 18개·가격 0 결측 규칙·추천 개수·판정 기준은 그대로 둔다. 새 평가의 전체 공식 요청 비교와 최대 메모리는 실제 실행 후 확정한다. 로컬 회귀 시험 통과나 `check` 결과를 실제 평가·등록·서비스 전환 완료로 기록하지 않는다.

## 시험의 코드 증빙

저장 평가 시험은 Git 작업 폴더에서 해당 체크아웃의 실제 커밋·실행 소스를 검수한 코드 증빙을 사용한다. Git이 없는 사본에서는 이미지 환경을 재현하는 시험용 커밋을 쓴다. 두 경우 모두 모델·입력·소스 해시 검사를 유지하며, 실제 Git 검사를 다른 체크아웃으로 돌리지 않는다. Git의 실행 소스가 HEAD와 다르면 코드 증빙 발급이 거부되는 것이 정상이다.

기존 워커 의존성과 `PYTHONPATH=.:data-pipeline`을 준비한 저장소 루트에서 다음 명령으로 전체 시험을 실행한다. 공식 학습·평가·등록·서비스 전환을 실행하는 명령이 아니다.

```bash
python -B -m unittest discover -s ml/retraining/tests -p 'test_*.py' -v
```
