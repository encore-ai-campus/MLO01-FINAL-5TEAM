# 구매·추천 시험 모델의 등록과 백엔드 확인

174번은 구매와 추천 시험 묶음을 팀 MLflow에 등록하고 백엔드가 시험 경로의 두 `current.json`을 읽는지 확인하는 작업이다. 구매는 173번 인계 후 등록한다. T-VER-01 측정 로그에는 두 모델을 한 번에 확인한 시간과 모델별 데이터셋 버전·코드 버전·평가 지표·학습 마감 시각을 남긴다.

## 등록 전 준비

43번에서 제공하는 MLflow 주소·RustFS 시험 버킷·워커 인증 설정을 사용한다. 두 모델은 같은 시험 번호를 사용한다. 구매의 등록명은 `rec_conversion`, 추천은 `rec_recommendation`이다.

| 준비물 | 확인할 내용 |
|---|---|
| 구매 시험 묶음 | 같은 학습의 `logistic.json`, `report.json`, 체크섬 |
| 추천 시험 묶음 | 같은 학습의 `ranker.txt`, `price-model.json`, `policy.json`, 입력 18개 순서와 가격 0 결측 규칙 |
| 추천 관계표 | 관계표 명세·생성 기록과 같은 시험 DB에서 확인한 적재·조회 결과. DB에 기록된 마지막 원본 행동 시각과 추천 모델의 `train_cutoff_at`을 대조한다. `data_cutoff_at`은 추출 경계이고 `verified_at`은 DB 검증 시각이다. |
| 모델별 `receipt.json` | 등록 태그 `deploy_version`, `feature_version`, `dataset_version`, `train_cutoff_at`, `code_version`과 평가 지표를 확인한다. 학습 마감은 실제 사용한 마지막 원본 행동의 UTC 시각이고, 코드 버전은 해당 학습 코드의 Git 커밋이다. 데이터 명세에는 표본 버전, 실제 입력 표 버전 또는 시험 파일의 SHA-256, 모델 SHA-256을 기록한다. |

워커 ZIP을 빈 디렉토리에 풀고 그 루트에서 아래 명령을 실행한다. 팀 저장소에서 직접 실행할 때에는 저장소 루트와 `data-pipeline/`을 `PYTHONPATH`에 포함한다. Ubuntu에서 LightGBM을 읽으려면 워커 이미지에 OpenMP 런타임(`libgomp1`)이 있어야 한다.

```sh
set -eu
sha256sum -c SHA256SUMS
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --only-binary=:all: -r ml/requirements-trial-registry.txt
python -m pip check
python -m ml.verify_trial_worker --inputs inputs
```

마지막 명령은 접속 없이 동봉된 두 모델과 고정 입력을 확인한다. 동봉한 합성 추천 관계표의 기대 행 수는 12행이다. 다른 시험 자료에서는 해당 관계표 명세의 행 수와 해시를 사용한다.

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
