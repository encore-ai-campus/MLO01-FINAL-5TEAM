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

경로는 pathlib.Path이며 client는 팀이 구성한 MlflowClient다. 사전에 만든 실험과 후보 전용 등록 모델을 사용한다. 기본 원본은 리비전과 파일별 해시로 참조하고 어댑터 설정과 가중치, 지시문과 출력 형식을 한 버전으로 기록한다. MLflow에는 원본 가중치와 학습 문항을 보내지 않는다. 작업자에서 별도 원본 파일을 대조한다. 재조회는 준비 상태를 검증하며 서비스 적재 여부는 실제 응답으로 별도 확인한다.

등록은 유지·보류를 포함하는 후보 이력이다. 서비스 별칭이나 트래픽을 변경하지 않는다. 정확도 상승 폭 0.2 이상, 정밀도 비하락, 두 모델의 응답 유효성을 모두 확인한다. 승인된 전환 후 실패 시 [복구 함수](lora_registry.py)의 recover에 재검증한 보고서, 고정 계획, 전환 전후 기록, 담당자가 제공한 복구·재시험 함수를 연결한다. 이전 버전과 동일한 시험 질문의 응답을 확인해야 복구 성공이다.
