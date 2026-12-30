# 게시 검증 및 미사용 이미지 정리

| 항목 | 내용 |
|---|---|
| 경로 | [prune.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/cleanup/prune.py) |
| 시그니처 | `class Engine` · `def Engine.connect(self)` · `def docker(path, method='GET')` · `def token()` · `def remote(tag, bearer)` · `def candidates(images, pins, now)` · `def aliases(tag, ident, digest, info)` · `def used()` · `def remove(item, bearer)` · `def free()` · `def cleanup(pins)` |
| 파라미터 | path, method, tag, bearer, images, pins, now, ident, digest, info, item |
| 호출 | Engine, docker, token, remote, candidates, aliases, used, remove, free, cleanup |
| 기능 | 로컬 소켓과 Docker Hub를 대조한다. 최근 두 버전, 24시간 이내 이미지, 사용 중인 이미지와 보호 목록은 정리하지 않는다. |
