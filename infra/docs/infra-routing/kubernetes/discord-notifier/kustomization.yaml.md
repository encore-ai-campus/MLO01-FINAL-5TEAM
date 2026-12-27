# kubernetes/discord-notifier/kustomization.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [kustomization.yaml](../../../../srcs/kubernetes/discord-notifier/kustomization.yaml) |
| 시그니처 | `Kustomization` |
| 파라미터 | `kustomize.config.k8s.io/v1beta1` |
| 호출 | `components.yaml` · `notifier.py` · `cards.py=embed/cards.py` |
| 기능 | 이벤트 알림기에 notifier.py와 embed/cards.py를 같은 코드 볼륨으로 공급한다. |
