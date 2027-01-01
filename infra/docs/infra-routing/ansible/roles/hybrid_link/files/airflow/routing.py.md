# routing.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/files/airflow/routing.py](../../../../../../../srcs/ansible/roles/hybrid_link/files/airflow/routing.py) |
| 시그니처 | `<module>`, `def location()`, `def dispatch_remote(task_id, args)`, `def route(task_id, original)`, `def route.run(*args, **kwargs)`, `def install(dag)`, `def install.read_request()` |
| 파라미터 | `training_location`, `args`, `task_id`, `original`, `kwargs`, `dag` |
| 호출 | `get_current_context`, `location`, `inspect.signature`, `dispatch_remote`, `hybrid_dispatch.dispatch`, `original`, `route`, `dag.get_task` |
| 기능 | 공통 DAG에 실행 위치 분기를 추가한다. 원격 코드가 없으면 실패하고 로컬 모드에서는 기존 함수를 호출한다. |
