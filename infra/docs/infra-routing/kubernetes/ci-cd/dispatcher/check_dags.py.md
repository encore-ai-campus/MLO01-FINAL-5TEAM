# Airflow 이미지의 DAG 검사

| 항목 | 내용 |
| --- | --- |
| 경로 | [check_dags.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/check_dags.py) |
| 시그니처 | `def check_publisher(pod, config)` · `def check_export_mode(dags, collect)` · `def check_export_tasks(dags)` · `check_release_gate(training, trigger, intake)`, `check_replay_routing(dag)`, `check_daily_worker()`, `load_dags()`, `check_performance_intake(training, intake)`, `check_performance_worker(training, intake)`, `check_worker(training)`, `main(role)` |
| 파라미터 | `pod` · `config` · `dags` · `role`은 `airflow`, `ml`, `airflow-task` 중 하나다. `training`과 `intake`는 두 학습 관련 DAG다. |
| 호출 | `check_publisher` · `check_export_tasks` · `runpy.run_path` · 디스패처 이미지 스모크 검사가 네트워크 없는 컨테이너에서 실행한다. |
| 기능 | 분리 수집 모드의 기존 학습 입력 마운트와 워커 환경변수 및 이미지 내 split_retraining 모듈을 검사한다. 기존 입력과 신규 수집 두 모드의 실행 순서, 계획 경로, 마운트를 검증한다. ML 이미지에서 #329 게시 모듈을 가져오고 월말 DAG 순서, 재생별 쓰기 경로, 일 배치와 ML 이미지 분리를 확인한다. DAG 4개 등록, 최초 일시정지, 중복 전달 방지, 이미지 교체 중 성능 하락 요청 재예약과 라우팅, 성능 하락 미충족 시 미전달, 학습 요청 및 감사·정책 대조를 확인한다. |

<!-- routing-signature: def check_release_gate(training, trigger, intake) -->
<!-- routing-signature: def check_release_gate.switching(path, *args, **kwargs) -->
<!-- routing-signature: def check_replay_routing(dag) -->
<!-- routing-signature: def check_daily_worker() -->
<!-- routing-signature: def check_daily_worker.context() -->
<!-- routing-signature: def load_dags() -->
<!-- routing-signature: def check_performance_intake(training, intake) -->
<!-- routing-signature: def check_performance_worker(training, intake) -->
<!-- routing-signature: def check_performance_worker.no_release(path, *args, **kwargs) -->
<!-- routing-signature: def check_worker(training) -->
<!-- routing-signature: def main(role) -->
