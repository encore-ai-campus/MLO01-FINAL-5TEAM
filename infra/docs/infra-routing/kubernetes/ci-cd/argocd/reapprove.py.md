# Delta 정지 중 복구 사전 검사에서 중단된 후보 재승인

| 항목 | 내용 |
|---|---|
| 경로 | [reapprove.py](../../../../../srcs/kubernetes/ci-cd/argocd/reapprove.py) |
| 시그니처 | `<module>` · `def require(test, message)` · `def check_history(record, ci, cd)` · `def check_receipts(candidate, ledger, ci)` · `def check_review(record, ci, dev, main)` · `def replan(candidate, prior, block)` · `def prepare(args, record)` · `def configure(config)` · `def idle()` · `def main()` |
| 파라미터 | `--ci` 성공 빌드 번호, `--cd` 복구 검사 실패 번호, `--dev`와 `--main`은 관리자가 원격에서 확인한 전체 SHA, `--enqueue`는 미리보기 지문 · pair |
| 호출 | pending.validate · pending.covers · release.preview · release.build_plan · runtime_code.legacy_digest · pending.make_record · pending.union · pending.atomic_write · rollout.approved_pair |
| 기능 | Jenkins 저장소 노드에서 CI·CD 보관본과 CI 성공 기록을 대조한다. 복구 검사로 중단된 review만 처리한다. Delta 보류 외에 계획이 달라지면 중단한다. Delta 제외 재승인에서도 서비스별 승인 조합을 정확히 대조한다. 재승인 시 Jenkins의 전용 재생 ID 및 실시간 판정기 ID를 다시 읽는다. |

## 사용 조건

- Jenkins 저장소 관리자 전용이다. 승인자나 임의 이미지·후보 JSON을 입력받지 않는다. 기존 CD 작업의 자동 재검사와 Discord 승인이 켜져 있어야 한다.
- 실행 전에 원격 dev와 GitOps main, Delta 정지, 현재 Jenkins 작업과 대기열, 복구 조합을 확인한다. 같은 dev의 검증 코드와 함께 실행한다. 도구는 원격 SHA를 직접 조회하지 않는다.
- 처음에는 `--enqueue` 없이 대상과 지문만 확인한다. 등록할 때 두 저장소가 그대로인지 다시 확인하고 같은 인자에 미리보기 지문을 추가한다. 다른 관리자가 동시에 등록하지 않도록 한다.
- 보관된 후보 바이트와 원래 CI 번호, 시도 횟수를 유지한다. 기존 승인 없이 새 계획 해시를 기록하고 CD 예약 검사가 Discord 승인을 받는다. 거절·만료·배포 중·부분 적용 기록은 재승인으로 변경하지 않는다.
- 검증은 [재승인 회귀 검사](../dispatcher/tests/test_reapprove.py.md)에서 확인한다.

파일 잠금 모듈은 관리 명령 실행 시 로드한다.
