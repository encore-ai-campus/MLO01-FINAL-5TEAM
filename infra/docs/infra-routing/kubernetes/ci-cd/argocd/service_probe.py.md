# 파드 응답 검사

| 항목 | 내용 |
|---|---|
| 경로 | [service_probe.py](../../../../../srcs/kubernetes/ci-cd/argocd/service_probe.py) |
| 시그니처 | `infra/srcs/kubernetes/ci-cd/argocd/service_probe.py::backend()` |
| 파라미터 | 대상 앱과 파드 내부 설정 |
| 호출 | 배포 제어기가 대상 컨테이너에서 실행한다. |
| 기능 | 서비스별 화면·모델·워커·스케줄러 응답을 검사한다. |
