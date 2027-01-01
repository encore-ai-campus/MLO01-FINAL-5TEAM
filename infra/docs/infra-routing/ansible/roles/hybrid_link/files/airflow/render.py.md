# render.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/files/airflow/render.py](../../../../../../../srcs/ansible/roles/hybrid_link/files/airflow/render.py) |
| 시그니처 | `<module>`, `def replace_once(text: str, before: str, after: str) -> str`, `def _validate_paths(source: Path, destination: Path) -> None`, `def render(source: Path, destination: Path, *, preserve_trial_279: bool=False) -> None` |
| 파라미터 | `REPLAY_TRAINING_LOCATION`, `text`, `before`, `after`, `source`, `destination`, `preserve_trial_279` |
| 호출 | `render`에서 `_validate_paths`, `replace_once`, `compile`, `shutil.copytree`, `shutil.copyfile`을 사용한다. 입력 파일은 routing.py, kustomization.yaml과 선택한 경우 trial-279.yaml이다. |
| 기능 | 승인된 GitOps 앱의 복사본을 유지하면서 외부에 선택 적용할 하이브리드 오버레이를 생성한다. |

<!-- routing-signature: def render(source: Path, destination: Path, *, preserve_trial_279: bool=...) -> None -->
