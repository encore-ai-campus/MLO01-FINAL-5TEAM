# kubernetes/ci-cd/dispatcher/ci.py

| 항목 | 내용 |
|---|---|
| 경로 | [ci.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/ci.py) |
| 시그니처 | `def control_review(root)` · `def check_control_review()` · `def read_carry(path)` · `def reuse_receipts(plan, carry)` · `def requested_targets(carry, unpublished)` · `def assign_images(plan, head, request)` · `class BuildRequest(NamedTuple)` · `def prepare(repo, base, head, *args, gitops_root=None, **options)` · `def validate_cutover(checkout)` · `def fetch_gitops(action)` · `def checkout_revision(checkout)` · `def _validated_gitops_checkout(checkout)` · `def gitops_plan(plan, checkout, carry=None)` · `def model_pair(tags, root=ROOT, *, apps=None)` · `def image_leaders(builds, pair)` · `def candidate(plan, receipts, publish)` · `def task_release(result, frozen=None)` · `def write_plan(args)` · `def collect_receipts(args)` · `def main()` · `def split_monitoring(plan, changed, apps)` · `def refresh_reuse(plan, ledger)` |
| 파라미터 | `repo`, `base`, `head`, `gitops_root`와 `BuildRequest`의 `full`, `carry`, `unpublished`로 검사 범위를 정한다. `action`은 GitOps 조회 방식, `checkout`은 원본 경로, `tags`, `receipts`, `publish`는 이미지 게시 결과, `frozen`은 검증한 배포 입력이다. |
| 호출 | `fetch_gitops` · `subprocess.run` · `subprocess.check_output` · `_validated_gitops_checkout` · `checkout_revision` · `validate_cutover` · `yaml.safe_load_all` · `control_review` · `check_control_review` · `hashlib.sha256` · `success.require_mount` · `success.read` · `detect` · `load_rules` · `matches` · `requested_targets` · `assign_images` · `reuse_receipts` · `gitops_plan` · `dag_bundle.hashes` · `model_pair` · `image_leaders` · `candidate` · `task_release` · `split_monitoring` · `gitops_separate_review` · refresh_reuse · success.add_matching_receipts |
| 기능 | `prepare`와 `gitops_plan`에서 같은 절차로 GitOps 원본과 등록 정보를 검사한다. 미게시 서비스는 최신 소스에서 다시 검사하고 같은 커밋의 검증된 이미지 기록만 재사용한다. 전용 워커는 독립적으로 빌드하며 이미지 재사용 시에도 API와 ML의 호환성 검사를 한 번 수행한다. 게시 결과를 검증해 GitOps 커밋과 이미지 digest를 배포 후보에 남긴다. GitOps 서비스에 속하지 않는 등록된 모니터링·알림 파일만 별도 검토 대상으로 기록한다. 파일 누락·경로 우회는 중단하며, 미등록 설정이 섞이면 기존 수동 검토 조건을 적용한다. 실행 시점에 읽은 CI 성공 기록으로 대기 요청의 게시 정보를 보완한다. 전체 재빌드와 미게시 역할은 재사용에서 제외한다. |
| GitOps 전환 | `main-head`, `read-main`, `read-review`는 고정한 원격과 브랜치만 조회하고 Git 명령 한 번에만 읽기 자격 증명을 전달한다. `preflight`는 앱 14개의 경로와 동기화 정책을 확인한다. `gitops-main.yaml`, `release-lock.yaml`, `recovery-access.yaml`, `gitops-source-guard.yaml`의 검토 지문을 `CD_ARGOCD_REVIEWED_SHA256`과 대조한다. |
| 변경 분류 | [replay/start.py](../../../../../srcs/kubernetes/replay/start.py)만 바뀌고 `replay-policy`가 선택되면 CI에서 검사한다. 다른 재생 매니페스트나 실행 파일이 섞이면 수동 검토를 요청한다. 기존 YAML 변경은 검증만 수행한다. Airflow DAG 변경과 대기 후보는 파일 세 개의 해시를 기록하고, 일 배치 태스크 설정은 고정한 입력으로 만든다. |

<!-- routing-signature: def prepare(repo, base, head, *args, gitops_root=..., **options) -->
<!-- routing-signature: def gitops_plan(plan, checkout, carry=...) -->
<!-- routing-signature: def model_pair(tags, root=ROOT, *, apps=...) -->
<!-- routing-signature: def task_release(result, frozen=...) -->

15개 Application 정의를 검사한다. live-decision 이관 전에는 기존 14개 소유권 목록도 허용한다.
