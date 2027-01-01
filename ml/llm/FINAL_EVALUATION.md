# 대화형 추천 최종 평가

이 명령은 저장된 응답을 읽는다. 외부 서비스 호출이나 학습은 하지 않는다. 모델 선정용 40문항은 기존 [비교 명령](SCORING.md)으로 채점한다. 최종 평가용 80문항과 정답은 프롬프트 조정이나 학습에 사용하지 않는다.

## 소수 문항 사전 검수

저장소 루트에서 다음 두 시험을 각각 실행한다. 첫 명령은 상품 근거 예시만 허용하는 대역으로 단위 동작을 검사한다. 두 번째 명령은 같은 사례에 실제 `evidence.v1` 규격 검사를 적용한다. 통합 시험과 채점 명령에는 `jsonschema`가 필요하다. 단위 시험만으로 규격 검증을 마쳤다고 판단하지 않는다.

```text
python -B -X utf8 -m unittest -v ml.llm.tests.test_chat_pilot
python -B -X utf8 -m unittest -v ml.llm.tests.test_chat_pilot.integration_suite
```

요청별 원본 기록이 준비되면 세 방식의 수집과 채점을 먼저 확인한다. 저장소 루트에서 승인된 분류표 경로를 `CSV`에 넣고 실행한다. 아래 ID는 네 유형에서 하나씩 지정한 모의 시험 예시다. 실제 시험에는 합의한 ID를 사용한다.

```text
python -B -X utf8 -m ml.llm.chat_pilot plan --mode mock --ids S11 F11 U11 C11 --catalog CSV > plan.json
python -B -X utf8 -m ml.llm.chat_pilot check plan.json turns.jsonl --catalog CSV > pilot-result.json
```

1. `plan`은 공식 80문항의 원본과 분류표를 검증한다. 중복 없이 일부 ID를 명시한다. 계획에는 질문과 필요한 앞 질문, 입력 지문과 수집 방식이 들어간다. 정답은 들어가지 않는다. 실제 수집은 처음부터 `--mode measured`로 별도 계획을 만든다.
2. 수집자는 `rule`, `base`, `lora`마다 같은 ID를 한 번씩 처리한다. 앞 질문이 있으면 같은 세션에서 먼저 적용하고 본 질문만 기록한다. 실제 응답을 받은 시점 또는 실패를 확인한 시점에 아래 표의 원본 일곱 필드와 `trace`를 보존한다. 모의 사전 검수에도 같은 증빙이 필요하다.
3. 아래 함수를 수집 지점에서 호출한다. 수집자는 이 예시의 `stream`에 새 UTF-8 JSONL 파일을 사용한다. `version`은 실제 적용 버전이고 `row`는 해당 호출에서 확보한 기록이다. 응답을 받지 못했을 때는 실패 기록을 남긴다. 누락된 행을 타임아웃으로 채우지 않는다.

```python
import json
from ml.llm.chat_pilot import capture

entry = capture(plan, method, question_id, version, row)
stream.write(json.dumps(entry, ensure_ascii=False, allow_nan=False) + "\n")
```

4. `check`는 행 순서와 무관하게 계획 지문·방식·문항 ID를 연결한다. 요청 ID, 버전, 앞 질문 적용, 시간, 원본 행 지문, 상품·순위·근거가 일치해야 한다. 행 누락·중복과 다른 계획의 기록은 거부한다. 별칭과 비교 순서의 승인 규칙은 정식 평가와 같은 `--policy` 파일을 지정한다.
5. 출력의 `scope`는 `pilot`, `final_evaluation`은 `false`다. `all_responses`는 화면 응답 유무만 나타내므로 방식별 `metrics`와 문항별 `status`, `route`, `interpretation_failure`, `screen`을 함께 본다. 되물음 화면이 있어도 해석 실패일 수 있다. 실측 여부와 관측 시각은 원본 로그에서 별도로 대조한다.

사전 검수용 JSONL은 최종 집계와 분리한다. 본 재생이 종료된 뒤에만 공식 80문항의 세 방식 응답을 새로 모아 아래 정식 절차로 채점한다. 이 명령은 모델이나 화면에 요청을 보내지 않는다.

## 정식 평가 실행

저장소 루트에서 jsonschema가 설치된 환경을 사용한다. CSV는 승인된 270개 분류표다. 화면 시험 원본과 모의 시험을 서로 다른 파일에 보관한다.

```text
python -B -X utf8 -m ml.llm.final_audit inputs CSV > inputs.json
python -B -X utf8 -m ml.llm.chat_capture score capture.json --catalog CSV > scored.json
python -B -X utf8 -m ml.llm.final_audit faults CSV < faults.json > checked.json
python -B -X utf8 -m ml.llm.chat_capture home visits.json > home.json
```

표준 입출력을 사용할 때는 UTF-8 바이트를 유지한다. 출력에는 원문 질문·응답이 들어가지 않도록 채점 결과와 입력 파일을 분리한다. 호출 ID와 버전에는 개인 식별자나 인증 정보를 넣지 않는다.

## 한 질문의 입력과 증빙

`capture.json`의 최상위 키는 `mode`(mock 또는 measured), `final_sha256`(inputs.json의 값), `records`다. 각 방식 rule, base, lora는 각각 `version`과 질문 ID를 키로 쓰는 `rows`를 갖는다. 기본과 후보는 어댑터까지 식별 가능한 서로 다른 버전을 적는다. 방식별로 4종 각 20문항을 한 번씩 기록한다. 이전 질문이 있으면 해당 세션에 앞 질문을 먼저 반영하고 현재 질문의 결과를 수집한다.

| rows의 한 건 | 수집 위치 |
| --- | --- |
| call_id | 중복 없는 호출 ID. 서버 request_id가 있으면 같은 값 |
| content | inputs.json의 해당 content 그대로. 이전 질문 포함 |
| elapsed_ms | 요청 시작부터 화면 표시 또는 실패까지의 실측 밀리초. 소수 허용, 판정 시 올림 |
| output | 원본 해석 문자열. 규칙 모드는 local 반환 객체의 JSON. 실패 시 failure만 있는 객체에 timeout, failed, refused, truncated 중 하나 |
| reply | 해당 호출의 채팅 응답 객체. 무응답은 null |
| log | 해당 호출에 대응하는 turns.jsonl 한 행. 무응답이고 로그도 없을 때만 null |
| evidence | 비교에 사용한 동일 순위의 evidence.v1 원본. 상품이 없는 조건이면 null 허용 |

원본 호출에서 해석 결과와 evidence.v1을 별도로 수집한다. 화면·로그만으로 원문을 재구성하지 않는다. 로그에는 독립적인 요청 ID가 없으므로 동시 요청을 행 순서로 짝짓지 않는다. 수집 측에서 호출별 대응 관계를 보장해야 한다. 서버 시각은 화면 시간의 대체값으로 쓰지 않는다. 화면에 상품이 있을 때 ID·가격·순서를 로그 및 근거와 대조한다. 상품별 근거의 버전과 값까지 비교한다. 조건이 다른 판은 분리하고 같은 입력으로 다시 수집한다. 누락된 결과를 임의로 채우지 않는다.

### 실측 요청과 원본 대조

실측 채점은 `chat_capture score`로 진행한다. 수집자는 각 요청이 끝날 때 위 일곱 필드의 원본을 보존하고 같은 행에 `trace`를 추가한다. 수집 시점의 기록이 없으면 실측 채점을 보류한다. 현재 작업자 로그만으로는 이 기록을 만들 수 없다.

| trace 필드 | 수집 및 검수 기준 |
|---|---|
| `request_id` | 독립적으로 추적한 요청 ID. 행의 `call_id` 및 응답·작업자 로그에 기록된 ID와 일치해야 한다. |
| `version` | 실제로 요청을 처리한 버전. 해당 방식의 버전과 일치해야 한다. |
| `previous_applied` | 앞 질문을 같은 세션에 적용했는지 나타내는 불리언. 이어 가기와 비교는 참, 다른 질문은 거짓이다. |
| `interpretation_ms` | 실제 해석 시간. 작업자 처리 시간·전체 시간을 넘을 수 없다. 3,000ms를 넘긴 모델 응답으로 정상 해석을 주장할 수 없다. 로그도 없는 무응답은 null을 허용한다. |
| `row_sha256` | `trace`를 제외한 해당 행을 아래 방식으로 직렬화한 뒤 계산한 SHA-256이다. 수집 시점과 채점 시점의 값이 다르면 거부한다. |

```python
import hashlib
import json

raw = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
row_sha256 = hashlib.sha256(raw).hexdigest()
```

모의 시험은 `mode=mock`으로 표시하고 위 일곱 필드만 사용한다. 축약된 입력을 받는 `final_audit score`는 모의 시험 전용이다. 채점기는 해시와 필드 간 일관성을 검사한다. 수집 출처와 버전의 진위는 실행 기록으로 확인한다.

## 해석과 화면 결과

- 상황은 필수 분류를 모두 포함하고 허용 범위를 벗어나지 않아야 한다. 지원 범위 밖인 상황 문항은 빈 분류와 되물음 화면을 함께 확인한다. 그 밖의 문항은 해석 일치와 상품 표시를 함께 요구한다. 상품이 없는 결과는 empty, 명시적 무응답은 no_response다. 별칭과 비교 순서 판단이 남으면 성공률을 미확정으로 둔다. 승인된 정책이 있으면 score에 `--policy 파일`을 추가한다. 정책의 selection_sha256에는 최종 문항 해시를 사용한다.
- 성공률과 시간 목표는 별도 지표다. 분모는 전체 80건, 종류별 20건이다. 잘못된 해석이 대체 검색으로 이어져도 모델에 정답을 부여하지 않는다. 질문별 route와 screen으로 구분한다. fixed는 안내나 이유가 고정 문구로 대체됐다는 응답 플래그다. 무응답이 한 건이라도 있으면 전체 5초 충족을 인정하지 않는다. `over_5000_ms`는 실제로 5초를 초과한 건만 센다.
- faults 입력은 같은 최상위 구조에 records의 키를 timeout, invalid, unknown, reason_error로 둔다. 각 건에 elapsed_ms, interpretation_ms, interpretation(원문 또는 null), dictionary(대체 검색 관측 여부), screen, fixed, before와 after(순서가 있는 상품 ID 배열)를 둔다. 원인별 장애 주입 기록은 별도로 보관한다. 전체 5초 이내에 해석 시간 초과와 형식 오류 시 대체 검색, 미연결 단어 되물음, 설명 실패 시 동일 상품과 고정 문구를 검사한다. 정확히 3,000ms인 경우에는 응답이 없을 때만 시간 초과로 본다.
- home 입력은 mode와 records만 쓴다. records의 off와 on 각각에 [방문 대조기](home_visits.py)의 batch, ledger, screens와 공통 workload_sha256을 넣는다. 같은 재생·부하 계획·방문 수에 서로 다른 배치 ID를 사용한다. 시간 초과·미표시·이전 목록만 보인 방문은 2.5초 초과로 센다. 정확한 p95를 산출할 수 없을 때 null을 0으로 해석하지 않는다.

장애 시험의 `before`에는 시간 초과·형식 오류의 경우 같은 조건에서 대체 검색으로 확인한 기준 목록을, 설명만 실패한 경우에는 설명 생성 전의 목록을 담는다. `after`와 상품 ID 및 순서가 같아야 한다. 설명 실패는 해석 대체 없이 고정 문구가 표시돼야 하며, 미연결 단어에는 상품이나 고정 문구 대신 되물음이 보여야 한다.

파일의 mode는 수집자가 지정한다. 실측 여부, 모델 버전, 동시 요청 연결 및 부하 계획의 진위는 실행 기록에서 별도로 확인한다. 채점 명령의 정상 종료는 파일 처리가 끝났다는 뜻이며 서비스 품질 통과 여부는 결과 지표로 판단한다.
