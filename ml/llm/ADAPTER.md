# 상황 해석 어댑터 비교와 교체 확인

기본 모델과 LoRA 어댑터를 적용한 후보의 기록을 [공용 채점기](SCORING.md)로 한 번에 비교한다. [판정 함수](adapter_gate.py)는 제공된 기록만 읽는다. 모델 호출, 학습, MLflow 등록, 작업자 변경, 복구 명령은 실행하지 않는다.

## 비교 전에 준비할 기록

1. 모델 선정용 문항이 먼저 병합됐는지 확인한다. 문항 출처와 사람의 검수 기록, 학습·선정·최종 평가 사이의 원본 상황 중복 0건, 확정 정답을 대조한다. 선정용 상황 질문만 비교에 사용한다. 정답은 모델 입력과 분리한다.
2. 사전에 선정한 기본 모델과 [공용 형식·분류표](README.md), 프롬프트, 요청 순서와 설정을 고정한다. 기본 모델에서는 기존 어댑터도 끈다. 후보의 어댑터는 오프라인 상황 해석 비교에만 쓴다. 서비스 호출에서 제외한다. [MLflow 현재 버전 검수](TRACKED_CYCLE.md)를 위해 이전 등록 번호와 구성 해시를 보존한다.
3. 결과를 보기 전에 최소 개선 폭과 단위·승인 근거를 확정한다. 비교 계획 원본의 SHA-256을 별도로 보관한다. 비교 시점에 다시 계산한 값을 승인 근거로 쓰지 않는다.

## 실행

작업 사본 루트에서 [공용 채점 환경](README.md)을 쓴다. `CSV`는 PM 확정 분류표 경로다. `PLAN`, `RUN`, `PROBES`는 각각 UTF-8 JSON 파일 경로다. `PLAN_SHA256`은 사전 보관한 계획 원본의 해시다. 다음 입력은 ML의 내부 검수 형식이다.

```text
python -B -X utf8 -m ml.llm.adapter_gate CSV PLAN PLAN_SHA256 RUN
python -B -X utf8 -m ml.llm.adapter_gate CSV PLAN PLAN_SHA256 RUN --probes PROBES
```

Python에서는 `evaluate_adapter(contract, plan_raw, expected_plan_sha256, run_raw, probes_raw=None)`를 호출한다. `contract`는 [Interpretation](generation.py) 객체다. 원문 문자열은 파일 바이트를 줄바꿈 변환 없이 UTF-8로 해석한 값이다. 해시는 소문자 16진수 64자리, 시각은 UTC의 `YYYY-MM-DDTHH:MM:SSZ` 형식으로 기록한다. 소수 초는 6자리까지, UTC 표기는 `+00:00`도 허용한다.

### 비교 계획 PLAN

| 필드 | 확인할 내용 |
|---|---|
| `questions` | [선정 원본](../../verification/llm-questions/model_selection.json)의 상황 질문 10개를 빠짐없이 담는다. 키는 질문 ID이며 값은 [채점 입력 형식](SCORING.md)의 `required`·`optional` 분류 키 목록이다. 원본의 목록 순서와 빈 목록도 유지한다. |
| `context` | `purpose`는 `select`, `scope`는 `situation`이다. `questions_sha256`, `settings_sha256`, `base_sha256`, `prompt_sha256`, `catalog_sha256`, `generation_sha256`을 함께 넣는다. 각각 순서와 문맥을 포함한 질문 입력, 공통 실행 설정, 기본 모델, 프롬프트, 분류표, 생성 형식의 해시다. |
| `selection` | 선정 문항 병합 시각 `merged_at_utc`와 검수 기록 해시 `review_sha256`을 담은 객체. 미확인 시 `null`. |
| `base_review_sha256` | 기본 모델 선정 기록의 해시. 미확인 시 `null`. |
| `candidate_adapter_sha256` | 이번 후보의 어댑터 해시. |
| `previous_bundle_sha256` | 비교 전 MLflow 현재 버전의 구성 해시. |
| `probe_questions_sha256` | 교체 전후와 복구 확인에 쓸 같은 시험 질문 파일의 해시. |
| `approval` | `approval_record`에 승인 기록 식별자, `approved_at_utc`에 승인 시각을 담는다. `improvement_unit`은 `absolute_ratio`만 지원한다. `minimum_improvement`는 0보다 크고 1 이하인 십진수 문자열이다. 미승인 시 객체 전체를 `null`로 둔다. 기본값은 없다. |

### 비교 실행 RUN

채점 직전에 원본 파일 바이트의 SHA-256과 [공용 문항 검사](selection.py)를 확인한다. 40문항 중 `kind`가 `situation`인 10개만 원래 순서로 골라 계획의 입력 해시와 정답 전체를 대조한다. [문항 검사](question_bank.py)는 Git LF 원본 또는 전체가 CRLF로 변환된 Windows 사본의 고정 해시를 먼저 확인한다.
두 경우 모두 `selection_sha256`에는 Git LF 원본 전체의 SHA-256을 기록한다. 혼합 줄바꿈, 질문·정답·공백 변경은 거절한다. 계획과 양쪽 기록이 서로 같아도 실제 원본과 다르면 채점을 중단한다. 질문과 기본 모델의 검수가 미확인인 경우는 채점 전 보류한다.

다음 코드는 검수된 원본 객체 `bank`에서 `context.questions_sha256`을 만드는 방법이다. 이 버전의 상황 질문에는 앞 질문이 없다. 실제 요청 순서와 본문은 호출 기록으로 별도 확인한다.

```python
import hashlib
import json

inputs = [{"id": r["id"], "question": r["question"]} for r in bank["questions"] if r["kind"] == "situation"]
raw = json.dumps(inputs, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
questions_sha256 = hashlib.sha256(raw).hexdigest()
```

- `plan_sha256`, `started_at_utc`, `base`, `candidate`를 넣는다. 병합과 승인은 시작 시각보다 앞서야 한다.
- 두 모델 모두 `context`, `adapter_sha256`, `responses`를 기록한다. 실제 사용한 `context`가 계획과 일치해야 한다. 어댑터는 기본 모델에서 `null`, 후보에서 계획의 어댑터 해시를 기록한다. `responses`에는 모든 질문 ID에 대응하는 원문 문자열 또는 [요청 실패 기록](SCORING.md)을 넣는다.
- 작업자 구성의 해시는 `base_sha256`, `adapter_sha256`, `prompt_sha256`, `generation_sha256` 네 필드를 키순으로 정렬하고 공백과 끝 개행을 생략한 UTF-8 JSON의 SHA-256이다. Python에서는 `json.dumps(parts, sort_keys=True, separators=(",", ":")).encode("utf-8")`로 바이트를 만든다. 구성 해시와 실제 MLflow 등록 버전은 별도로 기록한다.

## 결과 판정

명령은 결과 JSON 한 건을 출력하면 종료 코드 0을 반환한다. 입력 오류는 2로 중단한다. 계획 해시·모델별 설정이 달라지거나, 정답·문항 ID·시각·개선 폭이 잘못되면 교체 절차도 중단한다. 먼저 `decision`과 `reason`을 확인하고, 이미 교체를 시도했다면 반드시 `switch_check`를 함께 확인한다.

| `decision` | 판정 기준 |
|---|---|
| `hold` | 선정 문항·기본 모델이 미확인일 때는 채점하지 않고 `models`를 `null`로 둔다. 승인 미확정, 요청 실패·원문 오류, 묶음 정확도 또는 정밀도 분모 0일 때도 보류한다. |
| `keep` | 묶음 정확도의 상승 폭이 기준에 못 미치거나 정밀도가 하락했다. |
| `eligible_for_review` | 상승 폭이 기준 이상이고 정밀도가 유지되거나 올랐다. 교체 전 검토 대상이다. |

`models.base`와 `models.candidate`에 같은 문항의 묶음 정확도·정밀도·전체 정답 비율과 실패 건수가 담긴다. `accuracy_gain`은 후보와 기본 모델의 묶음 정확도 차이를 기약분수로 나타낸 값이다. 계산할 수 없으면 `null`이다. `minimum_improvement`, `improvement_unit`과 대조한다. 판정은 원래의 분자·분모를 사용한다. 실패가 있으면 보류하는 처리는 ML의 안전 조치다.

### 교체 확인 PROBES

실제 비교 원문의 `run_sha256`, 교체 전 작업자의 `previous_worker_sha256`, 현재 단계 `phase`와 그 단계까지의 확인 기록을 넣는다. 각 단계의 기록은 `stage`에 단계명, `bundle_sha256`에 관측한 구성 해시, `questions_sha256`과 `response_sha256`에 시험 질문과 응답 해시, `passed`에 검사 결과를 불리언으로 담는다. 무응답은 해당 단계의 값을 `null`로 남긴다.

| `phase` | 필요한 단계별 기록 | `switch_check` |
|---|---|---|
| 파일 없음 | 비교 결과만 확인 | 교체 검토 대상은 `await_precheck`, 나머지는 `blocked` |
| `before` | `before`에 후보 사전 시험 | 이전 작업자와 비교 실행이 일치하고 대상 후보의 시험이 통과하면 `precheck_passed`, 나머지는 `blocked` |
| `after` | `before`, `after`에 교체 전후 후보 시험 | 두 검사 모두 통과하면 `candidate_verified`, 실패·누락·무응답·판본 불일치는 `rollback_required` |
| `restored` | `before`, `after`, `restored`에 교체 시도와 이전 구성 복구 후 시험 | 교체 대상의 사전 시험이 통과했고 교체 직후 실패가 기록됐으며 이전 작업자와 복구 후 구성이 일치해 시험도 통과하면 `rollback_verified`, 나머지는 `rollback_unverified` |

교체 직후의 실패 근거는 같은 시험 질문에 대한 `after` 단계의 실패 응답, 다른 구성 해시의 관측 또는 명시적인 무응답(`after`가 `null`)이다. 실패 응답과 다른 구성 관측에는 유효한 응답·구성 해시와 불리언 검사 결과가 필요하다. 단계 누락, 다른 단계 기록의 복사, 질문 불일치, 잘못된 입력은 교체 직후 안전을 위해 복구가 필요하다고 판정해도 복구 완료의 근거로는 인정하지 않는다.

이 도구는 입력 기록 사이의 일치 여부를 확인한다. 승인 주체와 원본 자료의 진위, 작업자가 실제로 사용한 구성, 자동 교체·복구 실행 사실은 원본 증빙으로 대조해야 한다.

## 학습과 비교를 연결하는 ML 호출부

[run_cycle](adapter_cycle.py)은 한 번의 호출에서 학습 입력 조립, 외부 학습 함수 호출, 비교 계획 보존, 기본 모델과 후보의 응답 수집, 공용 판정을 차례대로 수행한다. 작업 실행자가 승인된 환경과 함수를 제공한다. 이 모듈은 GPU를 생성하거나 레지스트리에 쓰지 않는다.

```python
from ml.llm.adapter_cycle import run_cycle

result = run_cycle(contract, catalog_bytes, spec_raw, expected_sha256, ops)
```

1. spec_raw는 UTF-8 JSON 원문이다. 실행 전에 검토한 원문의 해시를 expected_sha256으로 별도 제공한다. selection, base_review_sha256, approval, previous_bundle_sha256, probe_questions_sha256은 위 PLAN 형식과 같다. 첫 학습의 승인 폭은 0.2다. base에는 model, revision, files를 넣고 training에는 seed 등 학습기가 읽는 고정 설정을 담는다.
2. settings.engine에는 model, revision, candidate와 동일 GPU·실행 설정을 기록한다. candidate는 후보용 별칭이다. settings.parameters에는 기본 model, 공용 structured_outputs, temperature 0, n 1, stream false를 담는다. 선택 항목은 빈 chat_template_kwargs와 양의 정수 max_tokens다. messages는 [지시문](focused_prompt.py)과 선정 문항으로 구성한다.
3. ops.now()는 UTC 시각 문자열을 제공한다. ops.train(payload)는 학습용 원본에서 지시문 예시 다섯 그룹을 뺀 275건과 고정 설정의 UTF-8 바이트를 받아 training_sha256과 adapter_sha256을 반환한다. 학습 실행자는 실제 모델 파일과 설정을 대조하고 제한 시간 및 종료 처리를 맡는다.
4. ops.freeze(plan_raw)는 PLAN 원문을 먼저 보존한 뒤 저장본의 SHA-256을 반환한다. 반환값이 다르면 추론을 호출하지 않는다. ops.complete(문항 ID, 요청 객체, 어댑터 해시)는 기본 모델에 None, 후보에 학습된 해시를 받는다. 실제 응답 본문의 message.content 원문 또는 채점 규격의 실패 객체를 반환한다. TimeoutError는 timeout으로 남긴다. 전송 계층은 실제 사용한 모델·리비전과 요청·응답을 별도로 기록한다.
5. 결과의 plan, run, report와 bundle을 보존한다. 비교 원문 재생 시 JSON을 UTF-8, ensure_ascii=False, separators=(",", ":")로 키 순서 변경 없이 직렬화한다. bundle은 기본 모델·어댑터·지시문·생성 규격의 해시 네 개를 담는다. hold와 keep은 전환하지 않는다. eligible_for_review도 전환 전 확인이 필요하다.

등록 시스템과 작업자에서 각각 독립적으로 읽은 version 문자열, bundle_sha256, scope 세 필드를 verify_readback(bundle, registration, worker)에 전달한다. 두 기록 모두 동일한 버전과 묶음 해시 및 situation 범위여야 한다. 등록·전환 권한을 부여하는 함수는 아니다. 실제 전환·복원 관측은 위 PROBES 절차로 확인한다.

[중복 억제 지시문 후보](distinct_prompt.py)는 예시를 유지하고 마지막 사용자 차례에만 지시를 추가한다. 기존 실측 입력에는 사용하지 않는다. 별도 비교 전에는 품질 개선으로 집계하지 않는다.

## 내려받은 기본 모델과 어댑터 검증

[모델 파일 검사](model_snapshot.py)는 원본을 읽기만 한다. 검증된 저장 경로와 별도로 보존한 원문 해시를 전달한다. 검수 중에는 파일을 변경하지 않는다.

```python
from ml.llm.model_snapshot import verify_base, verify_adapter

base = verify_base(snapshot_dir, base_bytes, base_sha256)
adapter_sha256 = verify_adapter(adapter_dir, receipt_bytes, candidate_adapter_sha256)
```

- base_bytes는 model, revision, files를 담은 JSON의 원본 바이트다. revision은 전체 커밋 ID다. files는 파일 이름을 키로, bytes 정수와 sha256을 값으로 갖는 객체다. 모델 설정·생성 설정·토크나이저 3개·가중치 색인과 모든 분할 파일을 대조한다. 모델은 일반 파일로 준비한다. 결과 base를 위 학습 명세의 base와 대조한다.
- receipt_bytes는 어댑터의 원래 설정 및 가중치 두 파일 이름을 각각 해시로 연결한 JSON 원본이다. 어댑터 자체가 아닌 이 JSON의 해시를 후보 식별자로 쓴다. 원래 학습 영수증과 경로를 수정한 이동용 설정을 섞지 않는다.
- 원본만 실행할 때는 verify_base만 사용한다. 이유 문장에는 어댑터를 지정하지 않는다. 파일 검증은 GPU 로딩이나 배포 승인 절차를 대체하지 않는다.

## 시험

가상 점수의 경계는 [단위 시험](tests/test_adapter_gate.py)으로 확인한다. 실제 공용 스키마와 PM 원본 CSV를 사용할 수 있으면 `ML_CATEGORY_GROUPS`에 CSV 경로를 지정해 [가상 응답 연동 시험](tests/adapter_checks.py)도 실행한다. `AdapterCheck`는 세 문항의 가상 입력을 이용해 판정·복구 분기를 검사한다. `SelectionCheck`와 명령행은 저장소의 고정 선정 원본을 읽는다. 원본 파일의 줄바꿈을 포함한 바이트가 달라지면 중단한다.

명령행 연동 시험은 상황 질문 10개에 대해 가상 응답과 시험용 승인 기록을 사용한다. 두 모델의 정밀도가 같고 정확도 상승 폭이 기준에 정확히 도달했을 때 교체 직후 실패 기록을 넣어 복구 필요 판정을 확인한다. 이전 구성의 정상 응답 기록을 추가한 뒤 복구 확인 판정도 검사한다. 시험용 개선 폭은 운영 설정에 사용하지 않는다.

```text
python -B -X utf8 -m unittest -v ml.llm.tests.test_adapter_gate
python -B -X utf8 -m unittest -v ml.llm.tests.adapter_checks
python -B -X utf8 -m unittest -v ml.llm.tests.adapter_cycle_checks
python -B -X utf8 -m unittest -v ml.llm.tests.test_model_snapshot
```
