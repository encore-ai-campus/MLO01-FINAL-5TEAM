# Airflow 학습 DAG 진입점

| 항목 | 내용 |
| --- | --- |
| 경로 | [common_model_retraining.py](../../../../../srcs/kubernetes/airflow/dags/common_model_retraining.py) |
| 시그니처 | `registration_pod()`, `checked_quality(spec)`, `wait_for_ml_release(context)`, `ForwardPerformanceDecline.execute(self, context)` |
| 파라미터 | `spec`은 공통 실행 요청, `context`는 Airflow 실행 문맥이다. |
| 호출 | Kustomize가 공통 DAG와 성능 하락 진입 DAG를 등록한다. [Cloud 렌더러](../../../../../srcs/terraform/scripts/airflow_identity.py)가 KubernetesExecutor의 작업별 S3 인증을 Web Identity로 설정하고 추천 관계 적재 작업에만 [DB Secret](../../../../terraform/identity.md)을 연결한다. |
| 기능 | 실제 마감 감사를 공통 정책·양쪽 입력 검사와 대조한다. 별도 진입 DAG는 성능 하락을 확인한 뒤 공통 DAG를 호출한다. |

<!-- routing-signature: def registration_pod() -->
<!-- routing-signature: def checked_quality(spec) -->
<!-- routing-signature: class ForwardPerformanceDecline(TriggerDagRunOperator) -->
<!-- routing-signature: def ForwardPerformanceDecline.execute(self, context) -->
<!-- routing-signature: def wait_for_ml_release(context) -->
