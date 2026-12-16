# 구매 전환 예측 10월 학습 실행

저장소 루트에서 Python 3.12와 `ml/conversion_model/requirements-training.txt`의 버전을 사용한다.

```text
python -m ml.conversion_model.workflows.train_october --config ml/conversion_model/config/october_training.json --sample <사용자_명단_명세.json> --snapshot <준비된_관측과_정답_폴더> --out <새_출력_폴더>
```

- 사용자 명단 명세는 `version`과 `tiers`를 담은 명세를 받는다. 사용 비율에 해당하는 사용자 목록의 파일명·인원·내용 SHA-256을 검사한다. 입력 폴더의 메타데이터에도 사용자 명단이 기록되어 있으면 설정과 일치해야 한다.
- 입력 폴더에는 `snapshot.json`, `observations.jsonl`, `visits.jsonl`, `truth.jsonl`이 있어야 한다. 기존 전처리에서 만든 `sequence-input-v1`·`purchase-label-v3` 준비 자료를 사용한다. 관측의 예측 번호를 정답과 연결하고, 세션 종료와 정답 확정 시각을 확인한다.
- 출력 폴더에는 `logistic.json`, `lightgbm.txt`, `preprocessor.json`, `report.json`을 저장한다. 보고서에서 설정·사용자 명단·입력·모델 해시, 기간별 행 수, 사용한 라이브러리 버전과 저장 후 확률 재현 결과를 확인할 수 있다.
- 표본 시험은 `python -m unittest discover -s ml/conversion_model/tests -v`로 실행한다.

## 177번 공식 Parquet 입력

기존 위 명령은 유지한다. 168번 인계 ZIP과 준비된 분할 Parquet에는 다음 명령을 사용한다. 모든 경로는 전달받은 실제 위치로 지정한다.

```text
python -m ml.conversion_model.workflows.train_purchase_parquet --sample <공식_manifest.json> --sample-identity <버전_명세.json> --handoff <168_인계.zip> --prepared <준비_폴더> --check-only
python -m ml.conversion_model.workflows.train_purchase_parquet --sample <공식_manifest.json> --sample-identity <버전_명세.json> --handoff <168_인계.zip> --prepared <준비_폴더> --out <새_후보_폴더>
python -m ml.conversion_model.workflows.evaluate_purchase_parquet --sample <공식_manifest.json> --sample-identity <버전_명세.json> --handoff <168_인계.zip> --prepared <준비_폴더> --models <새_후보_폴더> --out <새_평가_폴더>
```

- 준비 폴더에는 `preparation.json`, `training.parquet`, `validation.parquet`, `development_evaluation.parquet`가 있어야 한다. 원본 생성·정답 판정은 데이터 담당의 결과를 사용한다.
- 입력 검사는 모델을 생성하지 않는다. 실제 학습에는 변경되지 않은 추적 소스의 Git 커밋이 필요하다. 출력은 `logistic.json`·`report.json`이다.
- 평가는 재학습 없이 `report.json`, `comparison.csv`, `first_coupon_targets.csv`를 저장한다. CSV의 `event_id`는 평가한 인계 행 식별자다. 과거 모델은 명시적인 `--reference`에서만 참고 평가하며 177번 후보 결과와 구분한다.

| 경로 | 책임 |
| --- | --- |
| `data_prep/purchase_parquet.py` | 공식 명단·원본·준비 행·정답·마감 대조와 입력 6개 인코딩 |
| `workflows/train_purchase_parquet/` | 입력 검사, 후보 학습·저장·재로딩, 코드·설정·자료 증빙 |
| `workflows/evaluate_purchase_parquet.py` | 같은 행의 저장 모델·장바구니 기준 비교 |
| `evaluation/session_metrics.py`, `coupon.py`, `tables.py` | 세션 가중 지표, 일관된 첫 쿠폰 대상과 결과표 |

필수 시험은 `python -B -m unittest ml.conversion_model.tests.test_purchase_parquet_training ml.conversion_model.tests.test_purchase_parquet_evaluation ml.conversion_model.tests.test_evaluation`이다. 합성 원본·명단과 모의 학습을 사용하며 실제 공용 자료 재학습이나 팀 등록을 실행하지 않는다.

새 177번 보고서는 `train_cutoff_at`, 첫 쿠폰 대상 CSV는 `occurred_at`을 출력한다. 받은 Parquet의 `event_time_utc`와 기존 보고서 파일은 변경하지 않는다. 등록 검사는 이전 `train_cutoff_time_utc`도 읽되 새 값과 동시에 있으면 두 시각이 같아야 한다.
