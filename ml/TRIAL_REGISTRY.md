# 구매·추천 시험 모델의 등록과 백엔드 확인

174번은 데이터 담당자가 전달한 공식 공용 2% 자료로 학습한 구매 묶음을 팀 MLflow에 등록하고 백엔드가 시험 경로의 `current.json`을 읽는지 확인하는 작업이다. 구매는 173번 인계 후 등록한다. 추천의 공식 묶음 등록·API 로딩 확인과 실제 두 모델의 현재 버전 전환은 202번 범위다. 아래 공통 등록 도구를 두 카드에서 재사용하며, T-VER-01 로그에는 대상 묶음의 데이터셋 버전·코드 버전·평가 지표·학습 마감 시각과 확인 시간을 남긴다.

## 공식 자료 기준

174번 시험 등록 CLI와 워커 사전 검사는 합성·자체 선정 표본 모델을 거부한다. `ml.official_sample`은 11/27 확정 인계의 버전, 전체 명단 157,092명과 명단 체크섬, 공식 사용자 파일, 인계 명세, 명단 변환 명세, 10월 848,343행·60,130명 자료의 체크섬을 학습 보고서와 대조한다. 등록 명세의 표본·데이터셋·코드 커밋도 일치해야 한다. 각 학습 보고서는 한 번만 읽어 공식 표본 검사와 모델 묶음 생성에 같은 내용을 사용한다. 등록 태그가 누락되거나 데이터 버전이 충돌하면 MLflow 실험을 생성하기 전에 중단한다.

모델 교체 검증과 추천 재학습이 호출하는 공용 `register_trial` 함수에는 174번의 10월 고정 명단 검사를 적용하지 않는다. 등록 명세·모델 체크섬과 추천 관계표의 준비·시간 조건은 공용 함수에서 검증한다.

시험 CLI는 등록 명세와 묶음 파일의 조건부 저장·체크섬 검사, 기존 후보 대조를 마친 뒤 새 실행 기록이 필요한 경우에만 MLflow 실험을 생성하거나 재사용한다. 기존 S3 파일과 내용이 다르거나 저장 권한이 없으면 실험 생성 전에 중단한다. 기존 버전을 재사용할 때도 요청한 실험과 실제 실행의 실험 번호를 대조한다. CLI는 기존 실험 이름을 조회하며 실험을 새로 만들지 않는다. 예약 방식으로 등록된 실행은 원래 예약 내용이 일치해야 한다. 예약 도입 전의 완료 기록은 예약과 두 해시 태그가 모두 없을 때만 기존 태그·지표·파일·예측을 대조한다. 워커가 이미 준비된 `experiment_id`를 전달하는 호출은 그대로 유지하며, 시험 CLI는 `experiment_id=None`과 `experiment_name`을 전달한다. 기존 실험을 삭제하는 정리 작업은 하지 않는다.

회귀 시험은 `python -m unittest ml.conversion_model.tests.test_trial_experiment_order ml.conversion_model.tests.test_official_registration`으로 실행한다. 외부 저장소·MLflow 호출은 메모리 대역으로 검사하며, 실제 팀 등록 성공을 뜻하지 않는다. 신규 라이브러리는 추가하지 않는다.

이 검사는 학습 기록과 확정 인계 체크섬을 대조하는 검사다. 원본 전체를 다시 학습하거나 학습 이력을 암호학적으로 증명하는 절차가 아니다. 공식 데이터가 변경되면 담당자가 제공한 인계 근거와 함께 이 계약을 검토해 갱신한다.

현재 실제 대조를 통과한 구매 보고서는 177번 공식 학습 실행의 report.json이다. 이 모델 파일은 173번 공식 인계 모델과 같은 해시다. 11/27 원본이나 과거 재현 보고서에 필수 공식 인계 체크섬이 없다면 등록 입력으로 사용하지 않고, 검수한 177번 보고서와 그 모델 파일을 함께 사용한다. 과거 보고서에 체크섬이나 커밋을 임의로 추가하지 않는다. 공식 기본 모델의 고정 입력 기대값은 173번 안내를 따른다.

추천은 공식 학습이 완료된 모델과 입력 18개·가격 0 결측 정책을 사용한다. 174번은 보고서와 등록 명세의 입력 버전 일치, 모델·정책 파일 체크섬과 실제 모델의 입력 순서를 현재 팀 dev의 기존 등록 함수로 검사한다. 후보 재구성·학습 및 호출 입력의 일치 검수는 177번과 202번에서 담당하며, 이 등록 모듈에서 미제출 학습 코드를 불러오지 않는다. 기존 모델의 표본 이름이나 코드 버전만 고쳐 사용하지 않는다. 새 모델이 준비되기 전에는 추천 등록을 보류한다.

기존 `registration-worker.zip`의 합성 모델과 합성 관계표 12행, `conversion-2026.11.29-1`·`rec-2026.11.29-1`의 등록 기록은 과거 기능 시험 이력이다. 현재 등록 입력·백엔드 공식 모델 인계 증빙으로 사용하지 않는다. 새 공식 워커 묶음은 아래 검사를 통과한 뒤 별도로 준비한다. 이 소스 보완은 이미 등록된 버전·별칭·현재 버전 파일을 삭제하거나 교체하지 않는다.

## 등록 전 준비

43번에서 제공하는 MLflow 주소·RustFS 시험 버킷·처리 작업 인증 설정을 사용한다. 두 모델은 같은 시험 번호를 사용한다. 구매의 등록명은 `rec_conversion`, 추천은 `rec_recommendation`이다.

| 준비물 | 확인할 내용 |
|---|---|
| 구매 공식 묶음 | 같은 공식 학습의 `logistic.json`, `report.json`, 체크섬 |
| 추천 공식 묶음 | 같은 공식 학습의 `ranker.txt`, `price-model.json`, `policy.json`, 입력 18개 순서와 가격 0 결측 규칙 |
| 추천 상품 관계 테이블 | 상품 관계 테이블 명세·생성 기록과 같은 시험 DB에서 확인한 적재·조회 결과. DB에 기록된 마지막 원본 행동 시각과 추천 모델의 `train_cutoff_at`을 대조한다. `data_cutoff_at`은 추출 경계이고 `verified_at`은 DB 검증 시각이다. |
| 모델별 `receipt.json` | 등록 태그 `deploy_version`, `feature_version`, `dataset_version`, `train_cutoff_at`, `code_version`과 평가 지표를 확인한다. 학습 마감은 실제 사용한 마지막 원본 행동의 UTC 시각이고, 코드 버전은 해당 학습 코드의 Git 커밋이다. 데이터 명세에는 표본 버전, 실제 입력 표 버전 또는 시험 파일의 SHA-256, 모델 SHA-256을 기록한다. |

새 공식 처리 작업 ZIP을 빈 디렉토리에 풀고 그 루트에서 실행한다. 174번 등록 실행에는 기존 ml/requirements-trial-registry.txt를 사용한다. 177번 입력 재구성 모듈을 불러오지 않으며 신규 라이브러리를 추가하지 않는다. 팀 저장소에서 직접 실행할 때에는 저장소 루트와 `data-pipeline/`을 `PYTHONPATH`에 포함한다. Ubuntu에서 LightGBM을 읽으려면 처리 작업 이미지에 OpenMP 런타임(`libgomp1`)이 있어야 한다.

```sh
set -eu
sha256sum -c SHA256SUMS
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --only-binary=:all: -r ml/requirements-trial-registry.txt
python -m pip check
python -m ml.verify_trial_worker --inputs inputs
```

마지막 명령은 접속 없이 동봉된 두 공식 모델과 등록 재로딩용 고정 입력을 확인한다. `probe_score`는 재로딩 전후 일치 검사값이다. 183번의 구매 확률 시험은 173번 `input.json`을 사용해 별도로 0.13299370166339736과 쿠폰 조건을 대조한다. 공식 자료로 생성한 해당 상품 관계 테이블 명세의 행 수와 체크섬을 사용한다. 기존 합성 12행 검증 결과를 다른 상품 관계 테이블의 증빙으로 재사용하지 않는다.

## 팀 환경에서 한 번에 측정하기

`TRIAL_URI`, `TEST_BUCKET`, `RUN_ID`, `REC_POSTGRES_DSN`은 승인된 시험 환경 값으로 설정한다. `LOGS`에는 이번 시도 전용 디렉토리를 지정한다. 같은 시도의 적재 명령으로 이미 만든 `relation-check.json`이 있으면 첫 번째 코드 블록을 건너뛴다.

```sh
set -eu
: "${LOGS:?}" "${REC_POSTGRES_DSN:?}"
mkdir "$LOGS"
python -m ml.rec_model.load_postgres_relations --bundle inputs/relations > "$LOGS/relation-check.json"
```

등록 시작과 종료 시각을 같은 로그에 UTC로 기록한다. 두 등록 결과는 각각 보관한다. 명령이 실패하면 오류를 확인한 뒤 같은 시험의 재시도 로그를 구분해 남긴다.

```sh
set -eu
: "${TRIAL_URI:?}" "${TEST_BUCKET:?}" "${RUN_ID:?}" "${LOGS:?}"
test -s "$LOGS/relation-check.json"
date -u '+register_start=%Y-%m-%dT%H:%M:%SZ' > "$LOGS/timing.log"
python -m ml.trial_registry --model-name rec_conversion --shared-tracking-uri "$TRIAL_URI" --bucket "$TEST_BUCKET" --trial-id "$RUN_ID" --training-folder inputs/conversion --receipt inputs/conversion/receipt.json > "$LOGS/conversion.json"
python -m ml.trial_registry --model-name rec_recommendation --shared-tracking-uri "$TRIAL_URI" --bucket "$TEST_BUCKET" --trial-id "$RUN_ID" --training-folder inputs/recommendation --receipt inputs/recommendation/receipt.json --relation-export inputs/relations/manifest.json --relation-check "$LOGS/relation-check.json" > "$LOGS/recommendation.json"
date -u '+register_end=%Y-%m-%dT%H:%M:%SZ' >> "$LOGS/timing.log"
```

1. **ML**은 두 결과의 `tags`와 `metrics`를 각 모델의 원본 증빙과 대조하고 네 필수 항목의 누락 수를 확인한다. `models_uri`는 실제 등록 버전이다. 프로그램은 이 버전을 다시 내려받아 모델 파일과 고정 입력 점수를 검증한다. 해당 실행의 RustFS 아티팩트에서 `MLmodel`과 모델 파일 위치를 확인한다.
2. **ML**은 두 등록 결과의 `current_key`와 기대 버전을 백엔드에 전달한다. 현재 버전 파일은 `trials/RUN_ID/모델폴더/current.json`에 있다. 팀 명령과 격리 시험용 기존 옵션 `--trial-tracking-uri`는 모두 검증된 `candidate`만 지정한다. 결과의 `production_before`와 `production_after`는 기존 운영 별칭이 유지됐는지 대조하는 값이다.
3. **백엔드**는 실제 API 로딩 로그 또는 응답에서 각 시험 경로를 읽었는지 확인한다. 구매의 `conversion_model_version`, 추천의 `rec_model_version`·`retriever_version`을 ML이 전달한 값과 대조한다. 요청 식별값·확인 시각과 최종 완료 시각을 같은 측정 기록에 남기고 시작부터 공동 확인 완료까지의 경과 시간을 기록한다.

T-VER-01 결과에는 한 등록 실행의 `models_uri`, `run_id`, 배포 버전, 네 항목별 값·누락·원본 일치 여부, 합산 누락 수와 확인 시각을 함께 남긴다. 데이터셋·코드·마감은 해당 학습 보고서, 지표는 해당 등록에 사용한 평가 보고서와 대조한다. 저장된 팀 실행 로그를 다시 검사했다면 원래 실행 시각과 재검수 시각을 구분하고, 현재 팀 API를 새로 확인한 것으로 표시하지 않는다. 별도 카드의 재등록 버전이나 다른 평가 구간의 지표로 대신하지 않는다.

## 공용 환경의 후보 잠금

공용 등록은 팀에 병합된 `candidate_lock(bucket, registry_name, trial_id)`를 사용한다. `REC_POSTGRES_DSN`으로 연결한 PostgreSQL의 세션 advisory lock을 게시기와 공유하며, 연결이 끝나면 잠금도 해제된다. 별도 S3 잠금 파일이나 로컬 상태 폴더를 만들지 않는다. DB 접속 설정은 인프라가 제공하며 ML 소스에 암호를 넣지 않는다. 로컬 모의 시험은 실제 DB 권한·등록 성공을 증명하지 않는다.

## 202번 실제 10월 모델의 등록 전 검사

### 이전 시험 candidate를 정리하는 순서

새 실행을 등록하기 전에 ML 담당이 기존 `candidate`(판정 대기 후보)를 조회한다. 다른 실행의 후보가 남아 있으면 등록기는 충돌로 중단하며, 그 전에 시험 파일이 저장될 수 있다. 따라서 등록 명령을 실행하기 **전에** 아래 조건을 확인한다. 후보 충돌 검사를 우회하거나 모델 등록 이력을 삭제하지 않는다.

1. 모델별 등록 이름, candidate 버전, 그 버전의 `trial_id`·`deploy_version`·모델 해시와 production을 기록한다. 기존 시험의 current.json·candidate-verified.json도 대조한다. 같은 등록 실행의 정상 재시도라면 후보를 해제하지 않고 기존 재시도 경로를 사용한다.
2. 종료한 본인 시험 후보인지 확인한다. 다른 담당자나 진행 중인 실행의 후보, production과 같은 후보, 사용 상태가 확인되지 않은 후보는 정리하지 않는다. production이 비어 있다는 사실만으로 API에서 미사용이라고 판단하지 않는다. 기존 시험 경로를 읽는 API·워커와 게시·복구 작업의 사용 여부도 확인한다. 경로 조회의 403은 미존재가 아니며, 확인할 수 없으면 보류한다.
3. 실제 변경 승인 후 기존 `ml.trial_registry.candidate_lock`으로 해당 버킷·등록 이름의 공통 잠금을 잡는다. 잠금 안에서 1번의 값과 사용 상태를 다시 대조한다. 후보가 없으면 해제는 생략한다. 값이 바뀌었거나 확인되지 않으면 중단한다.
4. 조건이 모두 맞을 때만 기존 `mlops.model_versions.ModelPublisher.release_owned_candidate(trial_id, deploy)`를 호출한다. 이 함수는 소유 실행과 배포 버전만 확인하므로, 2~3번의 사용 여부·production 보호 검사를 대신하지 않는다. ML은 기존 함수를 호출하며 인프라 소스를 수정하거나 별도의 별칭 삭제 구현을 만들지 않는다.
5. 같은 잠금 안에서 candidate가 없어졌는지, production 및 기존 등록 버전·태그가 유지되는지 다시 읽어 기록한다. 기존 모델 파일, 등록 실행, 시험 current.json, S3 묶음은 삭제·변경하지 않는다. 결과가 예상과 다르면 새 등록을 시작하지 않는다.
6. 잠금을 해제하고 새 실행 ID로 공식 모델을 등록한다. 등록기가 공통 잠금을 다시 사용하므로 바깥 잠금을 잡은 채 등록 함수를 호출하지 않는다. 사이에 다른 후보가 생기면 기존 충돌 검사에 따라 중단하며 새 후보를 임의로 지우지 않는다. 등록 실패 후 이전 후보를 자동 복원하지 않고 현재 상태와 실패 원인을 다시 확인한다.

이 절차는 후보 별칭 정리와 새 등록 준비이며, 현재 버전 게시·production 전환과는 별개다. 후보 소유권 함수의 로컬 모의 시험은 실제 공유 잠금·API 미사용·별칭 변경 성공을 증명하지 않는다. 사용 여부 확인이 끝나지 않았으면 준비 문서에 미확인으로 남긴다.

202번은 177번에서 학습·평가한 두 실제 모델을 등록하고 현재 버전 파일을 그 묶음으로 바꾸는 작업이다. 위 174번 명령이 만드는 `trials/.../current.json`과 `candidate`는 시험 경로다. 이 결과만으로 202번의 실제 현재 버전 전환이나 T-VER-01·02 완료를 판정하지 않는다.

`ml.october_registration`은 외부 접속 없이 등록 명세와 모델·평가·상품 관계 테이블 증빙을 대조한다. 학습·등록·업로드·별칭 이동·현재 버전 변경을 하지 않는다. 기존 `ml.trial_registry`의 태그·파일·상품 관계 테이블 검사와 177번의 팀 입력 모델 로더를 재사용한다. 실행에는 **177번 학습·검수 환경을 그대로 사용**한다. 추천 입력 코드 검사에서 pandas·PyArrow도 불러오므로 위의 174번 경량 `requirements-trial-registry.txt`만 설치한 환경으로는 충분하지 않다. 202번을 위한 새 패키지나 설치 파일은 추가하지 않았다.

| 준비물 | 대조 내용 |
|---|---|
| 구매 학습 폴더 | 177번의 `logistic.json`, `report.json`. 공식 2% 표본과 완료된 학습, 소스 파일 해시 목록·기록된 학습 커밋, 실제 마지막 학습 행동을 확인한다. |
| 추천 학습 폴더 | 177번의 새 팀 입력 경로에서 만든 `ranker.txt`, `policy.json`, `price-model.json`, `request-samples.json`. 현재 후보·피처 코드, 입력 18개·가격 0 결측 정책, 저장 파일을 확인한다. 기존 오프라인 모델의 버전 칸만 바꿔 사용하지 않는다. |
| 평가 명세·원본 | 177번 제출 결과를 사용한다. 명세에는 `scope: 177_submitted_first_evaluation`, `model_sha256`, `training_report_sha256`, `code_version`, `sample`, `evaluation_period_utc`, `metrics`, `counts`, `source_evaluation`, `source_evaluation_sha256`을 기록한다. 원본 보고서를 직접 읽어 지표·건수·학습 모델·평가 구간을 대조한다. 추천은 `input_code_version`과 평가의 `fixed_manifest`도 필요하다. |
| 등록 `receipt.json` | 위 등록 태그와 `sample_version`, `model_sha256`, `input_tables`, `metrics`를 실제 증빙에서 가져온다. `deploy_version`은 아직 예약되지 않은 제안일 수 있다. 로컬 표본의 `dataset_version`은 해당 보고서의 표본 버전이며 입력별 파일 SHA-256은 따로 기록한다. |
| 추천 상품 관계 테이블 | 실제 묶음에 포함할 상품 관계 테이블의 `manifest.json`, `export_report.json` 또는 원래 생성 기록, CSV·JSON, 같은 상품 관계 테이블의 DB 검증 결과가 필요하다. 174번의 합성 12행 검증 결과로 다른 상품 관계 테이블을 대신하지 않는다. |

현재 202번 등록 지표는 두 모델 모두 **177번에 제출한 11/29 00:00 이상~11/30 00:00 미만(UTC)의 첫 평가**를 사용한다. 구매는 제출 ZIP의 PC 1 평가 원본, 추천은 같은 ZIP의 추천 평가 원본을 연결한다. 구매의 10월 개발 평가는 과거 근거로 보존하고 등록 대표 지표와 섞지 않는다. 이 변경은 평가 근거의 연결을 바로잡는 것으로, 저장 모델·학습 표본·학습 커밋·학습 마감 시각을 바꾸거나 재학습하지 않는다.

`source_evaluation`과 추천의 `fixed_manifest` 경로는 평가 명세 파일이 있는 폴더 기준으로 읽는다. 구매는 원본의 공식 사용자 명단 파일 해시·학습 설정 해시와 학습 보고서를 대조하고, 학습 세션 중복 0건 및 구매 시각 행동 제외 여부를 확인한다. 추천은 원본에 기록된 고정 평가 명세 해시·요청 파일 해시·표본·건수·관계표를 대조한다. 등록 명세의 `evaluation_evidence`에는 같은 `source_evaluation_sha256`, `period_utc`, `counts`를 넣는다. 코드 버전 태그는 실제 학습 커밋이며 PC 1 평가를 실행한 소스 버전으로 덮어쓰지 않는다. 원본·명세의 지표를 함께 바꿔도 제출 원본과 다르면 실패한다.

구매 등록 지표는 `session_weighted_ap`, `session_weighted_brier`, `prediction_ap`, `prediction_brier`, `first_coupon_sessions`이며 원본의 로지스틱 결과에서 읽는다. 추천은 원본 `metrics.lightgbm`의 `recall@10`, `ndcg@10`을 사용한다. 로컬 통과는 자동 교체 승인이나 실제 팀 API 통과를 의미하지 않는다. 출력의 `automatic_promotion_approved`는 `false`로 유지한다.

MLflow는 지표 이름의 `@`를 허용하지 않으므로 등록 함수에서만 `recall@10` → `recall_at_10`, `ndcg@10` → `ndcg_at_10`으로 대응시킨다. 평가 원본·등록 명세의 이름과 값은 유지하며, 등록 결과의 `metrics`는 원본 이름, `mlflow_metrics`는 서버 이름이다. 재로딩 검수에서는 명시한 이름 대응 후 값을 대조한다. 두 이름을 동시에 제공해 충돌하거나 다른 지원하지 않는 지표 이름을 주면 외부 등록 전에 거부한다. 모델·입력·평가 결과와 자동 교체 기준을 변경하는 처리는 아니다.

구매 `input_tables`의 키는 `training.parquet`, `validation.parquet`, `development_evaluation.parquet`다. 값은 학습 보고서 `splits`의 각 `input_sha256`이다. 추천은 `official_october.parquet`, `handoff_candidates.parquet`, `team_events.sqlite`, `interest_batches.json`과 `training_relation_<UTC 마감>`별 SHA-256을 사용한다. 이는 역할을 나타내는 명세 키이며 실제 파일명을 바꾸지 않는다. `ml.october_registration.input_tables(model_name, report)`가 기대 목록을 반환한다. 파일 체크섬을 실제 Delta 버전 번호로 표기하지 않는다.

```sh
python -m ml.october_registration --model-name rec_conversion --training-folder completed177/conversion --receipt conversion-receipt.json --evaluation conversion-evaluation.json --out checks/conversion-preflight.json
python -m ml.october_registration --model-name rec_recommendation --training-folder completed177/recommendation --receipt recommendation-receipt.json --evaluation recommendation-evaluation.json --relation-export relations/manifest.json --relation-check relation-check.json --out checks/recommendation-preflight.json
python -m unittest ml.conversion_model.tests.test_october_registration
```

추천 출력은 순위 학습·조기 종료 검증·학습 중 사용한 상품 관계 테이블을 포함한 마지막 입력·배포에 묶을 상품 관계 테이블의 마지막 원본 행동을 구분한다. 등록용 `train_cutoff_at`은 이 묶음의 마지막 입력 시각이며, 기존 계약대로 DB 상품 관계 테이블의 `train_cutoff_at`과 같아야 한다. DB 검사를 실행한 `verified_at`이나 추출 경계 `data_cutoff_at`을 학습 시각으로 대체하지 않는다. 상품 관계 테이블이 학습·검증보다 이른 마지막 행동을 가진다면 통과시키지 않는다.

검사 성공의 의미는 **로컬 파일과 기록의 일치**다. 과거 Git 체크아웃을 다시 확인하거나 DB에 새로 접속한 결과는 아니다. 출력은 `version_reserved`, `mlflow_registered`, `current_pointer_changed`, `production_changed`를 모두 `false`로 남기고 T-VER-01·02와 실제 팀 API를 미확인으로 표시한다. 실제 등록 승인 뒤에는 기존 등록 함수와 팀의 현재 버전 게시 구현을 사용해 MLflow·저장소를 다시 읽고 두 판정 로그를 남긴다. 기존 결과 파일은 덮어쓰지 않는다.

### 현재 버전 전환 전에 확인할 입력과 배포 경로

모델 명세의 입력 버전을 온라인 검수 기록에 복사하는 것으로 입력 일치를 판정하지 않는다. ML은 실제 호출 코드가 만든 후보 ID·순서·입력값을 같은 요청의 학습용 재구성과 대조하고, 공식 저장 모델의 점수도 비교한다. 가상 요청으로 실행한 로컬 시험과 실제 API·Redis에서 확보한 요청의 검수 결과는 구분한다. 데이터의 `feature_version`·`feature_revision`, API의 `REC_FEATURE_DEFINITION_VERSION`, 모델 입력 코드 지문은 서로 다른 항목이다.

서비스 전환 전에는 공통 게시기의 `MODEL_BUCKET`·`MODEL_PREFIX`, 추천 API의 `REC_BUNDLE_BUCKET`·`REC_CURRENT_KEY`, 구매의 `CONVERSION_MODEL_SOURCE`, 실제 버전 조회 API 위치를 기존 배포 설정에서 확인한다. Compose 기본값과 격리 시험 설정은 실환경의 값으로 간주하지 않는다. 추천 현재 파일 경로는 게시기가 생성하는 경로와 일치해야 한다. 구매는 실제 마운트에 어떤 절차로 원본 묶음이 반영되는지 확인한다.

ML은 모델·검수 자료 작성, 설정 읽기, 기존 등록·게시 함수 호출 및 결과 대조를 담당한다. 공용 환경변수·마운트·인증·컨테이너 재시작은 해당 배포 담당자의 작업으로 분리한다. 경로가 확인되지 않았거나 실제 API가 아직 배포되지 않았다면 소스 PR은 준비할 수 있지만, 현재 버전 전환·T-VER-01·02·202번 전체 완료를 선언하지 않는다.
