# kubernetes/ci-cd/config/gitops_check.py

| 항목 | 내용 |
|---|---|
| 경로 | [gitops_check.py](../../../../../srcs/kubernetes/ci-cd/config/gitops_check.py) |
| 시그니처 | `def live_decision(docs)` · `def live_environment(entries)` · `def local_inputs(path)` · `def stream_layout(deployments)` · `def inventory(root)` · `class BindingSources(NamedTuple)` · `def bindings(name, rule, pod, sources, brokers)` · `def validate(root)` · `def main()` |
| 파라미터 | `docs` · `entries` · `path` · `root` · `name` · `rule` · `pod` · `sources` · `brokers` · `deployments` · GitOps 루트와 선택적 계획 파일 |
| 호출 | `redis_transition.validate_consumer` · `redis_transition.legacy_patch` · `check.read` · `require` · ci.checkout_revision, external_refs.requirements, pinned_inputs.freeze |
| 기능 | 실시간 판정기의 실행 명령과 환경변수, 가동 시 인계 승인 해시를 검사한다. Redis가 전용 설정을 참조하면 Spark 판정과 Delta 적재가 모두 정지 상태인지 확인한다. 모든 스트림의 Kafka 브로커와 서비스별 실행 설정 참조를 검사한다. Redis에 한해 기존 마운트 패치의 전체 해시와 감시기 이미지 일치를 검사한다. 등록한 앱과 보호 정책을 대조하고 Kustomize 결과의 이미지·외부 설정 참조를 검증한다. 검증한 Nginx 설정과 일 배치 입력을 계획에 고정한다. |
