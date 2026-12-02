# 구매·추천 시험 모델의 등록과 백엔드 확인

174번은 데이터 담당자가 전달한 공식 공용 2% 자료로 학습한 구매와 추천 묶음만 팀 MLflow에 등록하고 백엔드가 시험 경로의 두 `current.json`을 읽는지 확인하는 작업이다. 구매는 173번 인계 후 등록한다. T-VER-01 측정 로그에는 두 모델을 한 번에 확인한 시간과 모델별 데이터셋 버전·코드 버전·평가 지표·학습 마감 시각을 남긴다.

## 공식 자료 기준

174번 시험 등록 CLI와 워커 사전 검사는 합성·자체 선정 표본 모델을 거부한다. `ml.official_sample`은 11/27 확정 인계의 버전, 전체 명단 157,092명과 명단 체크섬, 공식 사용자 파일, 인계 명세, 명단 변환 명세, 10월 848,343행·60,130명 자료의 체크섬을 학습 보고서와 대조한다. 등록 명세의 표본·데이터셋·코드 커밋도 일치해야 한다. 각 학습 보고서는 한 번만 읽어 공식 표본 검사와 모델 묶음 생성에 같은 내용을 사용한다. 등록 태그가 누락되거나 데이터 버전이 충돌하면 MLflow 실험을 생성하기 전에 중단한다.

모델 교체 검증과 추천 재학습이 호출하는 공용 `register_trial` 함수에는 174번의 10월 고정 명단 검사를 적용하지 않는다. 등록 명세·모델 체크섬과 추천 관계표의 준비·시간 조건은 공용 함수에서 검증한다.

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

## 공용 환경의 후보 잠금

공용 등록은 팀에 병합된 `candidate_lock(bucket, registry_name, trial_id)`를 사용한다. `REC_POSTGRES_DSN`으로 연결한 PostgreSQL의 세션 advisory lock을 게시기와 공유하며, 연결이 끝나면 잠금도 해제된다. 별도 S3 잠금 파일이나 로컬 상태 폴더를 만들지 않는다. DB 접속 설정은 인프라가 제공하며 ML 소스에 암호를 넣지 않는다. 로컬 모의 시험은 실제 DB 권한·등록 성공을 증명하지 않는다.
