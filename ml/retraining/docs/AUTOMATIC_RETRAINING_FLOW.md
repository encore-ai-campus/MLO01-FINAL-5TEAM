# 자동 재학습 흐름도

[공용 재학습의 ML 작업](../README.md) · FR-REC-03

공용 Airflow 흐름 `common_model_retraining`은 구매와 추천의 입력을 모두 검사한 뒤 학습을 시작한다. 교체 여부는 모델별로 판정한다. **작업이 성공했더라도 새 모델을 서비스 중이라고 판단하려면 `apply`의 반환값과 API에서 확인한 버전이 모두 필요하다.**

## 입력 생성부터 비교까지

공용 흐름으로 요청을 보내는 두 경로가 있다. 두 경로의 작업은 공용 작업 17개에 포함되지 않는다.

- **정기 실행** — `replay_automation`의 `close_day`에서 학습 마감이 됐는지 확인한다. `trigger_training`은 실행할 요청이 있을 때만 공용 흐름을 시작한다.
- **성능 하락** — `performance_decline_retraining`의 `forward_validated_request`가 [성능 하락 요청](PERFORMANCE_START.md)을 검사해 공용 흐름으로 전달한다.

```mermaid
flowchart TD
    A["마감에 따른 요청"] --> C["공용 요청과 실행 ID 확인"]
    B["성능 하락 요청"] --> C
    C --> D["구매 요청 생성"]
    C --> E["공용 품질 검사"]
    C --> F["추천 요청 생성"]
    D --> G["구매 조건과 입력 검사"]
    E --> G
    E --> H["추천 조건과 입력 검사"]
    F --> H
    G --> I["두 입력 모두 준비 완료"]
    H --> I
    I --> J["구매 모델 학습"] --> M["구매 성능 비교"]
    I --> K["추천 관계표 적재"] --> L["추천 모델 학습"] --> N["추천 성능 비교"]
    classDef shared fill:#e3ecfb,stroke:#446597,color:#18375c
    classDef buy fill:#daf4ef,stroke:#22766b,color:#10483f
    classDef rec fill:#f1eaff,stroke:#7754aa,color:#402666
    class C,E,I shared
    class D,G,J,M buy
    class F,H,K,L,N rec
```

그림의 두 갈래는 작업 간 의존성을 나타낸다. 공용 흐름은 한 번에 실행 하나, 작업 하나만 허용한다. ‘두 입력 모두 준비 완료’는 두 `prepare` 작업을 기다리는 조건이다. 별도 작업은 생성하지 않는다.

공용 품질 검사가 실패하거나 어느 한쪽의 입력 준비가 실패하면 두 모델 모두 학습을 시작할 수 없다. 이때 선행 작업 실패로 실행하지 못한 `apply`는 보류 건수에 넣지 않는다.

## 비교 결과에 따른 등록과 교체

```mermaid
flowchart TD
    A{"비교 판정"} -->|유지| B["기존 모델 유지 · keep"]
    A -->|보류| C["교체 보류 · defer"]
    A -->|후보| D["후보 등록 단계"]
    D -->|추천 검사 함수 누락| C
    D -->|등록 완료| E{"교체 전 검수 통과?"}
    E -->|미통과 또는 격리 시험| C
    E -->|통과한 일반 실행| F["새 버전 게시"]
    F --> G{"게시 후 검수 통과?"}
    G -->|통과| H["정상 교체 · switched"]
    G -->|미통과| I["되돌림 · rolled_back"]
    classDef wait fill:#fff2d2,stroke:#a06812,color:#664108
    classDef ok fill:#daf4ef,stroke:#22766b,color:#10483f
    classDef restore fill:#fbe4e2,stroke:#b45446,color:#762a26
    class C wait
    class H ok
    class I restore
```

- **유지와 보류** — 비교 결과가 `keep`이면 기존 모델을 유지한다. 표본 부족 등으로 교체 여부를 결정할 수 없으면 `defer`다. 두 경우 모두 `register`와 `apply`가 판정을 전달하므로 작업 성공만으로 등록이나 교체를 셀 수 없다.
- **등록과 게시** — `candidate`만 등록 대상이다. 추천의 게시 후 검사 함수가 없으면 등록을 보류한다. 등록 후에도 [교체 전 검수](SERVICE_VALIDATION.md)를 통과해야 게시한다. 격리 시험에서는 검수 결과와 관계없이 서비스 전환을 차단한다.
- **게시 후 확인** — 새 버전의 정상 동작을 확인한다. 추천은 실제 요청의 정상 응답과 순위 방식까지 일치해야 한다. 검사 결과가 거짓이면 이전 버전으로 되돌린다. 검사 중 예외가 발생하면 복구를 시도한 뒤 예외를 다시 전달하므로 반환값이 `rolled_back`인 경우와 구분한다.

## 공용 작업과 단계 대조

[모델별 작업 정의](../airflow_tasks.py)와 [판정 함수](../steps.py)는 [판정 기준](../targets.json)을 사용한다. 아래 표에서 여러 단계에 나타나는 작업은 한 번만 센다.

| 단계 | Airflow 작업 ID | 확인할 내용 |
|---|---|---|
| 입력 생성 | `request`, `quality`, `model_request`, `model_request__1` | 실행 ID를 대조하고 감사 기록을 읽는다. 구매와 추천은 같은 스냅샷과 학습 마감을 사용한다. |
| 입력 검사 | `conversion_model.gate`, `rec_model.gate`, `conversion_model.prepare`, `rec_model.prepare` | 모델별 요청과 품질 결과를 대조하고 입력을 검증한 뒤 학습 마감을 기록한다. |
| 학습 | `conversion_model.train`, `rec_model.relations`, `rec_model.train` | 양쪽 준비가 끝나야 구매 학습과 추천 관계표 적재를 시작할 수 있다. 추천 학습에는 적재한 관계표가 필요하다. |
| 비교 | `conversion_model.compare`, `rec_model.compare` | 같은 실행의 기존 모델과 후보 모델을 정해진 평가 기간과 기준으로 비교한다. |
| 보류 | 모델별 `compare`, `register`, `apply` | 최초 보류 단계와 사유를 확인한다. 별도 보류 작업은 없다. |
| 등록 | `conversion_model.register`, `rec_model.register` | 비교를 통과한 후보의 등록 기록을 확인한다. |
| 교체 | `conversion_model.apply`, `rec_model.apply` | 교체 전 검사, 게시, 게시 후 검사를 한 실행에서 확인한다. |
| 되돌림 | 모델별 `apply` | 게시 후 검사 실패 시 이전 버전과 복구 후 API가 읽은 묶음의 체크섬을 대조한다. |

공용 작업 17개에는 직접 연결이 30개 있다. 그림에는 순서를 중심으로 표시했다. 두 모델의 `gate`는 준비 이후에도 같은 모델의 학습·비교·등록·적용에 검사 결과를 직접 전달한다. 추천은 관계표 적재에도 이 결과를 쓰며 학습에서 준비한 입력과 관계표를 함께 읽는다.

저장소에서 공용 흐름은 `mlops/retraining_dag.py`에 정의한다. 두 시작 경로는 `infra/srcs/kubernetes/airflow/dags/`의 `replay_automation.py`와 `common_model_retraining.py`에서 확인할 수 있다.

## 팀 실행 기록과 추가 확인 항목

2026년 12월 21일 18시 53분(한국 시각)에 수집한 공용 실행 6건을 모델별로 나눠 확인했다. 적용 결과는 유지 3건, 되돌림 2건, 선행 실패에 따른 미실행 7건이다. 당시 공용 제어부의 대조 기준은 `27e1cbd`였다. 재생 자동화는 일시 정지 상태였고 성능 하락 요청 흐름은 등록되지 않았다. 위 시작 경로는 저장소 구현을 설명한다.

| 추천 실행 ID | 게시한 후보 | 되돌림 확인 결과 |
|---|---|---|
| `rehearsal-ml-20261210-r1` | `rec-2026.12.10-1` | `rec-2026.12.03-1`로 복구했다. API 응답과 묶음 체크섬이 일치했다. 같은 실행의 적용 재시도는 한 건으로 집계했다. |
| `rehearsal-ml-20261210-r2` | `rec-2026.12.10-2` | 작업 17개가 성공했지만 추천 적용 결과는 `rolled_back`이었다. API 두 곳 모두 `rec-2026.12.03-1`과 복구한 묶음의 체크섬이 일치했다. |

다음 두 결과는 수집한 실행에 없었다. 팀 실행 후 같은 실행 ID로 아래 기록을 추가한다.

- **보류** — 모델, `defer`가 처음 발생한 단계와 사유, 적용 전후 동일한 서비스 버전과 체크섬.
- **정상 교체** — 후보와 등록 버전, `switched` 반환값, 교체 후 API의 새 버전과 묶음 체크섬. 추천은 정상 응답과 순위 방식도 대조한다. 별도 재게시 결과는 제외한다.
