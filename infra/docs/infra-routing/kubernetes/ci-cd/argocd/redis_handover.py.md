# kubernetes/ci-cd/argocd/redis_handover.py

| 항목 | 내용 |
|---|---|
| 경로 | [redis_handover.py](../../../../../srcs/kubernetes/ci-cd/argocd/redis_handover.py) |
| 시그니처 | `def expected_files(name, *, promoted=...)` · `def digest(data)` · `def inputs(items)` · `def verify_inputs(summary)` · `def one(items, kind, name)` · `def mounted(spec)` · `def settings(dep, name)` · `def policy(spec)` · `def running_id(pod, spec)` · `def parent(obj, kind)` · `def members(items, dep, pods)` · `def fleet(items, rendered)` · `def snapshot(items, rendered, summary, revision)` · `def read_files(cd, read, name, spec)` · `def running(cd, read, expected=...)` · `def validate_offsets(proof, snapshot)` · `def check_proof(snapshot, proof)` · `def preflight(snapshot, proof, jobs, lock, resume_guard=...)` · `def activation(snapshot, evidence, app)` |
| 파라미터 | `resume_guard` · `items` · `rendered` · `revision` · `snapshot` · `proof` · `jobs` · `lock` · `app` · `cd` · `read` · `expected` |
| 호출 | code.redis_mode · `code.snapshot` · `code.source_digest` · `code.legacy_digest` · `release.non_evicted_pods` · `redis_transition.validate_watcher` · `release_lock.check_owners` · `job_guard.blocking` · `read` |
| 기능 | 모든 컨슈머 파드의 실행 코드 공급 방식이 배포 명세와 같은지 확인한다. 중지된 관련 Job이 있으면 잠금 소유권과 함께 재개 거부 정책과 파드 종료 증빙을 요구한다. 공개 ConfigMap 네 개의 지문과 세 컨슈머 및 복구 감시기의 기동 상태를 대조한다. 최초 동기화 증빙과 오프셋, 복구 PVC와 실행 파일을 확인한다. GitOps 배포에서는 외부에서 전달한 클라이언트로 실제 파일을 읽어 검사한다. |
