# render.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/files/airflow/render.py](../../../../../../../srcs/ansible/roles/hybrid_link/files/airflow/render.py) |
| 시그니처 | `<module>`, `def replace_once(text: str, before: str, after: str) -> str`, `def render(source: Path, destination: Path, *, preserve_trial_279: bool=...) -> None` |
| 파라미터 | `REPLAY_TRAINING_LOCATION`, `text`, `before`, `after`, `source`, `destination`, `preserve_trial_279` |
| 호출 | `replace_once`, `compile`, `shutil.copytree`, `shutil.copyfile`, `routing.py`, `kustomization.yaml`, `trial-279.yaml`, `render` |
| 기능 | 승인된 GitOps 앱의 복사본을 유지하면서 외부에 선택 적용할 하이브리드 오버레이를 생성한다. |
