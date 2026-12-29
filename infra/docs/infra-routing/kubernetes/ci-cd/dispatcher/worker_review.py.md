# kubernetes/ci-cd/dispatcher/worker_review.py

| 항목 | 내용 |
|---|---|
| 경로 | [worker_review.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/worker_review.py) |
| 시그니처 | `def candidate_image(args)` · `def baseline(app, live, rendered)` · `def review(args, live, rendered)` · `def main()` |
| 파라미터 | `--app` · `--build` · `--head` · `--revision` · `--candidate` · `--success` · `--live` · `--rendered` |
| 호출 | `release.select_images` · `success.published` · `success.read` · `cutover.compare` · `cutover.runtime_images` · `cutover.worker_image` |
| 기능 | 한 워커의 기존 파드 및 배포 설정을 대조하고 같은 Jenkins 빌드의 후보와 성공 기록에서 대상 digest를 검사한다. 검토 결과만 출력한다. |
