# verify_pods.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/files/airflow/verify_pods.py](../../../../../../../srcs/ansible/roles/hybrid_link/files/airflow/verify_pods.py) |
| 시그니처 | `<module>`, `def documents(path)`, `def _check_base(base, candidate)`, `def _install_policy(base, candidate, configs, work, *, preserve_trial_279)`, `def _load_dag(configs, work)`, `def _check_mounts(pod, configs, remote)`, `def _check_mode(dag, configs, template, mode)`, `def check(base, candidate, work, *, preserve_trial_279)` |
| 파라미터 | `path`, `base`, `candidate`, `configs`, `work`, `preserve_trial_279`, `pod`, `remote`, `dag`, `template`, `mode` |
| 호출 | `documents`, `check`, `_check_base`, `_install_policy`, `_load_dag`, `_check_mode`, `_check_mounts`, `yaml.safe_load_all`, `settings.task_instance_mutation_hook`, `TaskInstance`, `refresh_from_task`, `PodGenerator.construct_pod` |
| 기능 | 기준과 후보 매니페스트, Airflow 훅, 17개 작업의 모드별 최종 파드 자원과 마운트를 오프라인에서 검사한다. |
