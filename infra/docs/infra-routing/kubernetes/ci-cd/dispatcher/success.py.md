# 서비스별 성공 버전 저장

| 항목 | 내용 |
|---|---|
| 경로 | [success.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/success.py) |
| 시그니처 | `def undeployed(ci_root, cd_root, head, excluded)` · `def require(ok, message)` · `def receipt(commit, image, role=...)` · `def published(candidate)` · `def observed(app, state)` · `def deployed(candidate, plan, events)` · `def read(path, phase)` · `def update(root, phase, build, changes)` · `def require_mount()` · `def main()` |
| 파라미터 | ci_root, cd_root, head, excluded, `ok` · `message` · `commit` · `image` · `role` · `candidate` · `app` · `state` · `plan` · `events` · `path` · `phase` · `root` · `build` · `changes` |
| 호출 | `Path` · `main` · `re.compile` · `ValueError` · `COMMIT.fullmatch` · `IMAGE.fullmatch` · `dict` · `require` · `re.fullmatch` · `receipt` · `containers.values` · `images.pop` · `json.loads` · `len` · `policy.items` · `policy_path.read_bytes` · `set` · `iter` · `next` · `observed` · `plan.get` · `published` · `selected.pop` · `selected.values` · `path.exists` · `path.read_bytes` · `type` · `changes.items` · `datetime.now` · `fcntl.flock` · `json.dumps` · `lock.fileno` · `max` · `msvcrt.locking` · `os.fsync` · `os.replace` · `read` · `services.values` · `tempfile.NamedTemporaryFile` · `tmp.close` · `tmp.fileno` · `tmp.flush` · `tmp.write` · `any` · `line.split` · `str` · `argparse.ArgumentParser` · `deployed` · `int` · `parser.add_argument` · `parser.parse_args` · `require_mount` · `update` |
| 기능 | DAG 단독 배포 시 기존 이미지 기록을 유지한다. 두 성공 기록의 서비스별 digest와 UTC 시각을 비교해 미배포 대상과 재사용 가능한 참조를 분리한다. 성공 볼륨을 검사하고 일반 배포 또는 단일 재배포의 확인된 이미지와 커밋을 기록한다. 프론트 성공 기록에는 정책에서 배포 후보 이미지를 사용하는 컨테이너들이 공유한 웹 이미지를 저장한다. 외부 이미지만 사용하는 cloudflared는 배포 로그로 검증을 확인하고 팀 이미지 기록에서는 제외한다. Redis는 복구 감시자와 일치하는 소비자 이미지만 기록한다. |
