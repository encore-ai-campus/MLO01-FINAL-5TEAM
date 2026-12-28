# inputs.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/files/airflow/inputs.py](../../../../../../../srcs/ansible/roles/hybrid_link/files/airflow/inputs.py) |
| 시그니처 | `<module>`, `class _TrainingInputs`, `def _TrainingInputs.__init__(self, shared, output, prepared)`, `def _TrainingInputs._checked_stat(self, path)`, `def _TrainingInputs.collect(self, path, *, tree=False)`, `def _TrainingInputs.artifact(self, ref, base=None)`, `def _TrainingInputs.document(self, ref, base=None)`, `def _TrainingInputs.samples(self, ref, base=None)`, `def _TrainingInputs.release(self, ref)`, `def _TrainingInputs.snapshot(self, folder)`, `def _TrainingInputs.manifests(self, context, env)`, `def _TrainingInputs.quality(self, context, frozen)`, `def _TrainingInputs.recommendation(self, base, spec)`, `def _TrainingInputs.preparation(self, spec, worker)`, `def _TrainingInputs.conversion(self, spec, worker, frozen)`, `def input_paths(shared: Path, context: dict, env: dict) -> list[Path]` |
| 파라미터 | `self`, `shared`, `output`, `prepared`, `path`, `tree`, `ref`, `base`, `folder`, `context`, `env`, `frozen`, `spec`, `worker` |
| 호출 | `_TrainingInputs`, `_checked_stat`, `collect`, `artifact`, `document`, `samples`, `release`, `snapshot`, `manifests`, `quality`, `recommendation`, `preparation`, `conversion`, `json.loads`, `Path.lstat`, `stat.S_ISLNK` |
| 기능 | 추천·구매 전환 모델별 입력 명세와 준비 결과에서 전달할 파일을 선별한다. |

<!-- routing-signature: def _TrainingInputs.collect(self, path, *, tree=...) -->
<!-- routing-signature: def _TrainingInputs.artifact(self, ref, base=...) -->
<!-- routing-signature: def _TrainingInputs.document(self, ref, base=...) -->
<!-- routing-signature: def _TrainingInputs.samples(self, ref, base=...) -->
