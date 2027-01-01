# 321 상황 해석 LoRA 작업

[비교와 교체 조건](ADAPTER.md)을 적용한다. 전용 Linux 작업자 한 대에서 학습 프로세스가 끝난 다음 로컬 vLLM을 기동한다. 서버 수명과 비용 한도는 인프라 담당이 독립적으로 설정한다. 학습 프로세스 제한은 7,200초다. 기동 대기 900초와 최대 20회 비교, 검증·회수 시간도 고려한다.

## 실행 입력

- 새 작업 디렉터리의 approved.json은 [판정 규격](adapter_cycle.py)의 base, settings, training, selection, base_review_sha256, approval, previous_bundle_sha256, probe_questions_sha256을 담는다. 승인 기록과 기존 버전 및 시험 질문의 실제 해시가 필요하다. 이전 실측을 재현한 명세는 운영 승인에 쓰지 않는다.
- base에는 고정 모델 이름, 리비전과 파일별 크기 및 해시를 넣는다. settings.engine은 `situation_runner.runner_config(base)`의 반환값이다. settings.parameters는 고정 상황 비교 설정과 `Interpretation(catalog_path=catalog).structured_outputs()`를 사용한다. 응답 상한은 2,048토큰이다. training은 승인된 고정 버전의 LoRA 설정이다.
- 명세와 학습 입력의 승인 SHA-256을 독립적으로 전달한다. 작업자에 고정 원본과 분류표를 미리 배치한다. RTX 4090 한 대와 [버전 검사](lora_job.py)에 명시한 학습 환경, 같은 가상환경의 vllm 실행 파일이 필요하다. 학습과 비교에서 원격 모델 코드를 실행하거나 가중치를 내려받지 않는다.
- 학습 대상 275건, 기본 모델 10건과 후보 10건을 구분한다. 시작 전에 원본 해시를 검사하고 계획을 비교 전에 고정한다. 기록은 attempt 아래에 남긴다. 같은 디렉터리에서 다시 실행하면 중단한다.

## 승인 후 담당 작업에서 호출

```python
from ml.llm.tracked_cycle import Training, submit, inspect_worker

task = Training(root, checkpoint, catalog, approved_spec_sha256, approved_training_sha256)
receipt = submit(task, client, experiment_id, candidate_model_name)
# 별도 작업자에서 승인된 작업 결과를 전달받은 뒤 실행한다.
worker = inspect_worker(worker_client, receipt, worker_checkpoint, evidence_path)
```

경로는 pathlib.Path이며 client는 팀이 구성한 MlflowClient다. 사전에 만든 실험과 비교 전용 등록 모델을 사용한다. 기본 원본은 리비전과 파일별 해시로 참조하고 어댑터 설정과 가중치, 지시문과 출력 형식을 한 버전으로 기록한다. MLflow에는 원본 가중치와 학습 문항을 보내지 않는다. 작업자에서 별도 원본 파일을 대조한다. 어댑터는 비교 전용이며 서비스 호출에 넣지 않는다.

## MLflow 현재 버전 검수

등록은 유지·보류를 포함하는 후보 이력이다. [검수기](current_version.py)는 MLflow에서 담당자가 지정한 비교용 현재 버전 별칭을 단계마다 조회한다. 기본 별칭은 없다. 최초 기본 모델도 같은 등록 모델에 현재 버전으로 준비돼 있어야 한다. 버전의 상태는 READY, 실행 상태는 FINISHED여야 한다. 등록 정보에 구성 해시 `bundle_sha256`, 범위 `scope=situation`과 해당 실행의 `bundle` 경로가 필요하다. 후보의 학습 입력·비교 실행 해시와 판정 태그도 대조한다. 별칭 조회가 실패하면 중단한다.

완료한 작업의 원본과 신뢰할 수 있는 등록 영수증을 사용한다. `audit_current`는 승인 명세·학습 입력을 대조하고 비교 결과를 다시 채점한다. 교체에는 묶음 정확도 0.2 이상 상승, 정밀도 비하락과 두 모델의 유효한 응답이 모두 필요하다. 비교용 현재 버전 변경과 복구는 담당 실행 절차에서 수행한다. 검수기는 학습·추론·별칭 쓰기를 수행하지 않는다.

```python
from ml.llm.tracked_cycle import audit_current

audit = audit_current(task, client, current_alias, receipt)
first = audit.before(before_probe)
# first를 저장하고 상태에 따라 승인된 비교 절차를 수행한다.
if first["status"] in ("verify_unchanged", "precheck_passed"):
    second = audit.after(after_probe)
    if second["status"] == "rollback_required":
        # 담당 실행 절차가 원래 별칭 대상을 복구한 뒤 같은 질문으로 시험한다.
        last = audit.restored(restored_probe)
```

| 조건 | 입력과 판정 |
|---|---|
| 유지·보류 | 두 단계에 모두 None을 전달한다. 번호·구성 해시·실행 ID가 같아야 각각 `keep_verified` 또는 `hold_verified`다. 보류는 후보 채택을 허용하지 않는다. |
| 교체 | [단계별 시험 기록](ADAPTER.md)의 before, after를 차례로 전달한다. 사전 시험이 실패하면 blocked다. 교체 후 후보 번호·해시·실행 ID 일치와 같은 질문의 시험 통과를 확인하면 `candidate_verified`다. |
| 복구 | 교체 후 실패 또는 명시적 무응답(None)은 `rollback_required`다. 원래 번호·해시·실행 ID로 돌아와 restored 시험을 통과하면 `rollback_verified`다. 재시험 실패는 `rollback_unverified`다. |

한 검수 객체로 순서대로 실행한다. 각 단계의 반환값과 원본 시험 기록은 별도 경로에 보존한다. 번호·출처·질문 불일치나 기록 누락은 성공으로 처리하지 않는다. MLflow의 각 시점 관측 결과는 실제 변경 작업 로그와 함께 확인한다.
