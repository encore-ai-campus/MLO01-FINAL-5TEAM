# 자동 재학습 흐름도

[제출 코드와 시험 명령](../README.md) · FR-REC-03 · FR-REC-04 · FR-PUR-03 · FR-PUR-04 · NFR-20 · NFR-28

공용 Airflow 흐름 `common_model_retraining`은 구매와 추천의 입력을 모두 검사한 뒤 학습을 시작한다. 교체 여부는 모델별로 판정한다. **작업이 성공했더라도 새 모델을 서비스 중이라고 판단하려면 `apply`의 반환값과 API에서 확인한 버전이 모두 필요하다.**

## 성능 하락 판정과 재학습 요청

**성능 하락으로 시작된 실제 재생 실행 기록은 없다.** 아래 그림은 추천 성능을 판정하는 코드와 공용 재학습으로 이어지는 조건을 보여 준다. 전용 DAG의 접수 응답은 모의했다. 이후 전달과 학습 시작은 소스에서 확인한 경로다.

```mermaid
flowchart TD
    A["성능 하락 판정과 요청<br/>가상 시험 39건 통과<br/>실제 재생 실행 기록 없음"] --> B{"최근 두 구간 모두<br/>하락 기준 충족?"}
    B -->|아니요| C["요청 없음"]
    B -->|예| D["구매·추천 입력 생성과 검사"]
    D -->|실패| E["제출 전 중단"]
    D -->|통과 후 제출| F["전용 DAG 접수 · 모의 응답"]
    F -.-> G["전용 DAG에서<br/>하락 판정·품질 재검사"]
    G -.->|통과| H["공용 DAG 요청"]
    H -.-> I["두 모델의 입력 준비 후<br/>모델별 학습 시작"]
    classDef test fill:#fff2d2,stroke:#a06812,color:#664108
    classDef code fill:#e3ecfb,stroke:#446597,color:#18375c
    class A,F test
    class G,H,I code
```

[성능 판정](PERFORMANCE_DECLINE.md)은 같은 11월 재생·추천 버전·관계표 버전·순위 방식에서 정답이 확정된 연속 72시간 구간 두 개를 본다. 각 구간은 유효 구매 요청이 500건 이상이고 NDCG@10이 0.3081582 이하여야 한다. [공통 설정](../targets.json)의 기준 0.342398에서 10% 하락한 값이며 경계를 포함한다.

| 12월 28일 로컬 시험 | 결과 |
|---|---|
| [판정 22건 통과](../tests/test_performance_decline.py) | 한 구간만 하락하거나 분포만 바뀌면 요청 조건을 충족하지 않는다. 늦게 확정된 정답과 비어 있는 최신 구간도 구별한다. |
| [요청 준비·전달 17건 통과](../tests/test_performance_start.py) | 공통 설정에서 두 점수가 모두 0.3081582이고 각 500건이면 `sustained_drop`이다. 마지막이 499건이면 `insufficient_requests`다. 하락이 확인돼도 학습 표본 기준 `T-RET-02`에 미달하면 제출 전에 중단한다. 입력 검사 통과와 전용 DAG 전달 시험은 소량 가상 자료용 설정을 썼다. |

그림의 점선은 실제 실행 기록이 필요한 부분이다. [전용 DAG](../../../infra/srcs/kubernetes/airflow/dags/common_model_retraining.py) `performance_decline_retraining`의 `forward_validated_request`는 하락 판정을 다시 확인하고, 조건 미충족 시 전달을 건너뛴다. 품질과 입력 검사까지 통과하면 같은 학습 실행 ID로 공용 DAG를 호출한다. [요청 접수](PERFORMANCE_START.md) 후 실제 시작을 확인하려면 두 DAG의 실행 ID와 요청 본문, 공용 DAG의 모델별 `train` 시작 기록을 대조한다.

## 입력 생성부터 적용까지

정기 경로는 [재생 자동화](../../../infra/srcs/kubernetes/airflow/dags/replay_automation.py) `replay_automation`의 `close_day`에서 마감을 확인한다. `trigger_training`은 [실행할 요청](../../../mlops/replay_training.py)이 있을 때만 공용 DAG를 호출한다. 두 시작 경로 모두 공용 DAG 호출 전에 [마감별 입력 명세와 검사 기록](../cutoff_inputs.py)을 준비한다. 정기·성능 하락 전용 작업은 아래 공용 작업 17개에 포함되지 않는다.

```mermaid
flowchart TD
    C["공용 요청과 실행 ID 확인"] --> D["구매 요청 생성"]
    C --> E["공용 품질 검사"]
    C --> F["추천 요청 생성"]
    D --> G["구매 조건 검사"]
    E --> G
    E --> H["추천 조건 검사"]
    F --> H
    G --> P["구매 입력 준비"]
    H --> Q["추천 입력 준비"]
    P --> J["구매 모델 학습"]
    Q --> K["추천 관계표 적재"]
    P --> K
    Q --> J
    J --> M["구매 성능 비교"] --> R["구매 등록 판정"] --> T["구매 적용 판정"]
    K --> L["추천 모델 학습"] --> N["추천 성능 비교"] --> S["추천 등록 판정"] --> U["추천 적용 판정"]
    classDef shared fill:#e3ecfb,stroke:#446597,color:#18375c
    classDef buy fill:#daf4ef,stroke:#22766b,color:#10483f
    classDef rec fill:#f1eaff,stroke:#7754aa,color:#402666
    class C,E shared
    class D,G,P,J,M,R,T buy
    class F,H,Q,K,L,N,S,U rec
```

그림의 두 갈래는 작업 간 선후 관계를 나타낸다. 공용 흐름은 한 번에 실행 하나, 작업 하나만 허용한다. 두 `prepare`를 모두 기다리는 교차 연결은 [모델별 작업 정의](../airflow_tasks.py)의 `require_both_preparations`에서 만든다. 그림은 주요 연결 20개를 보여 준다. 검사 결과와 입력을 이후 작업에 직접 넘기는 연결까지 포함한 전체 목록은 아래 표에 있다.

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

[공용 DAG 정의](../../../mlops/retraining_dag.py)에 있는 작업 17개와 직접 연결 30개를 대조했다. 아래 단계는 공용 DAG 밖에서 시작하거나 한 작업 안에서 여러 결과로 갈린다.

| 흐름도 단계 | 실제 호출과 확인 지점 |
|---|---|
| 성능 하락 판정 | ML의 `performance_gate`가 [성능 보고서](../performance_decline.py)를 판정한다. 전용 DAG의 `forward_validated_request`가 같은 기준을 재검사한다. |
| 입력 생성 | 정기는 `trigger_training`, 성능 하락은 [요청 준비 함수](../performance_start.py)에서 `prepare_cutoff_request`를 거친다. 공용 DAG는 검증된 요청을 구매·추천으로 나눈다. |
| 재학습 시작 | 두 모델의 `prepare`가 모두 성공한 뒤 구매는 `train`, 추천은 `relations`를 거쳐 `train`에서 학습한다. |
| 보류 | 모델별 `compare`, `register`, `apply`에서 최초 `defer`와 사유를 찾는다. |
| 등록 | 모델별 `register`에서 `candidate`의 등록 기록을 확인한다. |
| 교체·되돌림 | 모델별 `apply` 안에서 게시와 검사, 필요시 복구를 수행한다. 반환값과 API가 읽은 버전·묶음 체크섬을 확인한다. |

### 공용 작업 전체 목록

| 그림의 단계 | 공용 Airflow 작업 ID | 직접 선행 작업 |
|---|---|---|
| 공용 요청과 실행 ID 확인 | `request` | 없음 |
| 구매 요청 생성 | `model_request` | `request` |
| 공용 품질 검사 | `quality` | `request` |
| 추천 요청 생성 | `model_request__1` | `request` |
| 구매 조건 검사 | `conversion_model.gate` | `model_request`, `quality` |
| 추천 조건 검사 | `rec_model.gate` | `model_request__1`, `quality` |
| 구매 입력 준비 | `conversion_model.prepare` | `conversion_model.gate` |
| 추천 입력 준비 | `rec_model.prepare` | `rec_model.gate` |
| 구매 모델 학습 | `conversion_model.train` | `conversion_model.gate`, `conversion_model.prepare`, `rec_model.prepare` |
| 추천 관계표 적재 | `rec_model.relations` | `rec_model.gate`, `rec_model.prepare`, `conversion_model.prepare` |
| 추천 모델 학습 | `rec_model.train` | `rec_model.gate`, `rec_model.prepare`, `rec_model.relations` |
| 구매 성능 비교 | `conversion_model.compare` | `conversion_model.gate`, `conversion_model.train` |
| 추천 성능 비교 | `rec_model.compare` | `rec_model.gate`, `rec_model.train` |
| 구매 등록 판정 | `conversion_model.register` | `conversion_model.gate`, `conversion_model.compare` |
| 추천 등록 판정 | `rec_model.register` | `rec_model.gate`, `rec_model.compare` |
| 구매 적용 판정 | `conversion_model.apply` | `conversion_model.gate`, `conversion_model.register` |
| 추천 적용 판정 | `rec_model.apply` | `rec_model.gate`, `rec_model.register` |

공용 요청에서 두 모델은 같은 스냅샷과 학습 마감을 사용한다. [품질 검사](../../../infra/srcs/kubernetes/airflow/dags/common_model_retraining.py)의 `checked_quality`는 감사 기록을 읽고 마감별 요청이면 두 모델의 입력 명세와 검사 기록도 확인한다. 각 `prepare`는 입력 검증 후 마감을 기록한다. [판정 함수](../steps.py)는 같은 실행에서 기존 모델과 후보 모델을 정해진 평가 기간과 기준으로 비교한다.

## 팀 실행 기록과 추가 확인 항목

2026년 12월 21일 18시 53분(한국 시각)에 수집한 공용 실행 6건을 모델별로 나눠 확인했다. 적용 결과는 유지 3건, 되돌림 2건, 선행 실패에 따른 미실행 7건이다. 당시 공용 제어부의 대조 기준은 `27e1cbd`였다. 재생 자동화는 일시 정지 상태였고 성능 하락 요청 흐름은 등록되지 않았다. 위 시작 경로는 저장소 구현을 설명한다.

| 추천 실행 ID | 게시한 후보 | 되돌림 확인 결과 |
|---|---|---|
| `rehearsal-ml-20261210-r1` | `rec-2026.12.10-1` | `rec-2026.12.03-1`로 복구했다. API 응답과 묶음 체크섬이 일치했다. 같은 실행의 적용 재시도는 한 건으로 집계했다. |
| `rehearsal-ml-20261210-r2` | `rec-2026.12.10-2` | 작업 17개가 성공했지만 추천 적용 결과는 `rolled_back`이었다. API 두 곳 모두 `rec-2026.12.03-1`과 복구한 묶음의 체크섬이 일치했다. |

다음 두 결과는 수집한 실행에 없었다. 팀 실행 후 같은 실행 ID로 아래 기록을 추가한다.

- **보류** — 모델, `defer`가 처음 발생한 단계와 사유, 적용 전후 동일한 서비스 버전과 체크섬.
- **정상 교체** — 후보와 등록 버전, `switched` 반환값, 교체 후 API의 새 버전과 묶음 체크섬. 추천은 정상 응답과 순위 방식도 대조한다. 별도 재게시 결과는 제외한다.
