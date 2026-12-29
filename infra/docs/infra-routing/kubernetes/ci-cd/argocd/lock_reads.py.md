# kubernetes/ci-cd/argocd/lock_reads.py

| 항목 | 내용 |
|---|---|
| 경로 | [lock_reads.py](../../../../../srcs/kubernetes/ci-cd/argocd/lock_reads.py) |
| 시그니처 | `class LockInventory` · `def LockInventory.__init__(self, get)` · `def LockInventory.require(ok)` · `def LockInventory.keep(row, *keys)` · `def LockInventory.metadata(cls, row, labels)` · `def LockInventory.pod(cls, row)` · `def LockInventory.job(cls, row)` · `def LockInventory.policy(cls, row)` · `def LockInventory.allowed(cls, query)` · `def LockInventory.policies(cls, rows, resources)` · `def LockInventory.read(self, query)` |
| 파라미터 | `self` · `cls` · `get` · `ok` · `row` · `keys` · `labels` · `query` · `rows` · `resources` |
| 호출 | `self.get` · `cls.require` · `cls.keep` · `cls.metadata` · `self.allowed` · `self.job` · `self.pod` · `self.policies` · `cls.policy` |
| 기능 | 배포 제한기에서 Job·파드 조회 및 이름으로 지정한 두 잠금 정책과 바인딩 조회만 처리한다. 중지와 소유 관계를 확인할 정보는 보존하고 실제 명령행과 환경변수는 제외한다. 불완전한 목록이나 잘못된 객체 조합은 거부한다. |
