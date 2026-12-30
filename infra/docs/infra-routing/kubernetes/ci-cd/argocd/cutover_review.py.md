# 복구 기준과 서비스 전환 준비

| 항목 | 내용 |
|---|---|
| 경로 | [cutover_review.py](../../../../../srcs/kubernetes/ci-cd/argocd/cutover_review.py) |
| 시그니처 | `<module>` · `def revision(value)` · `def verified_image(name, data)` · `def image_review(name, data)` · `def airflow_review(live, target, schedule)` · `def review(data)` |
| 파라미터 | 표준 입력 JSON의 app, main과 서비스별 증빙 |
| 호출 | success.receipt · cutover.compare · policy_checks.runtime_valid · cutover.mlflow_handover.snapshot |
| 기능 | 운영 쓰기 없이 이미지 후보, 외부 설정과 전환 후 차이를 검토한다. |

## 사용 방법

저장소 루트에서 `python infra/srcs/kubernetes/ci-cd/argocd/cutover_review.py`에 대상 하나의 JSON을 표준 입력으로 전달한다. 출력은 검토 전용이다. 종료 코드 0은 보고서 생성 성공만 뜻한다. 실제 승인·잠금·배포·복구 검사는 기존 CD에서 다시 수행한다. 원본 스냅샷과 자격 증명은 Git에 넣지 않는다.

- Redis와 피드백은 각각 `app`에 `redis-consumer`, `feedback-bronze-1216`을 지정한다. 원격 전체 SHA인 `dev`, `main`, 성공 빌드 번호 `build`, `candidate.json`의 내용인 `candidate`, CI 성공 기록 `ledger`, 기존 복구 조합 `pairs`가 필요하다. 두 SHA가 맞을 때만 해당 앱의 검토용 차이를 출력한다. 복구 이미지와 소비 위치·체크포인트 호환성을 별도로 검증하고 다른 앱의 등록값은 보존한다. main 변경 시 다시 검사한다.
- `cart-worker`는 같은 CI 증빙에 DB 스키마 검증 결과 `db_schema_verified`를 추가한다. 테이블 생성 전에는 생략한다. DB 확인 후에도 기존 워커의 수신 중단 지원과 최초 교체 절차, 이전 digest 복구 확인이 필요하다.
- `airflow`, `mlflow`는 `main`과 기본 네임스페이스의 `live` Kubernetes List, 같은 main에서 렌더링한 `rendered` 배열을 전달한다. Secret은 제외한다. Airflow는 #279 두 ConfigMap, #283 파일이 있는 airflow-dag, airflow-task-release, airflow-training을 포함한다. `schedule`은 실제 재생 담당자가 확정한 세 필드만 받는다. after_projection은 기존 외부 자료를 유지하고 목표 리소스로 교체한 가정의 차이다. 기존 실행 정지 여부나 스토리지 접근을 증명하지 않는다.
- MLflow에는 Deployment, Service, ReplicaSet, Pod, EndpointSlice, HPA 목록이 필요하다. snapshot은 수동 전환 검토 자료다. Argo 추적 상태, 쓰기 중단과 잠금, 실험·아티팩트 조회 해시를 별도로 확인한 뒤 기존 전후 비교를 사용한다.
