# 서비스별 성공 버전 저장

| 항목 | 내용 |
|---|---|
| 경로 | [success.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/success.py) |
| 시그니처 | `def require(ok, message)` · `def receipt(commit, image, role=...)` · `def published(candidate)` · `def observed(app, state)` · `def deployed(candidate, plan, events)` · `def read(path, phase)` · `def update(root, phase, build, changes)` · `def main()` |
| 파라미터 | `ok` · `message` · `commit` · `image` · `role` · `candidate` · `app` · `state` · `plan` · `events` · `path` · `phase` · `root` · `build` · `changes` |
| 호출 | `Path` · `main` · `re.compile` · `ValueError` · `COMMIT.fullmatch` · `IMAGE.fullmatch` · `dict` · `require` · `re.fullmatch` · `receipt` · `images.pop` · `len` · `observed` · `published` · `selected.pop` · `json.loads` · `path.exists` · `path.read_bytes` · `type` · `changes.items` · `datetime.now` · `fcntl.flock` · `json.dumps` · `lock.fileno` · `max` · `msvcrt.locking` · `os.fsync` · `os.replace` · `read` · `services.values` · `tempfile.NamedTemporaryFile` · `tmp.close` · `tmp.fileno` · `tmp.flush` · `tmp.write` · `any` · `argparse.ArgumentParser` · `deployed` · `int` · `line.split` · `parser.add_argument` · `parser.parse_args` · `str` · `update` |
| 기능 | CI 게시 결과와 CD 검증 로그를 각각 확인해 서비스별 성공 커밋과 이미지 digest를 다른 볼륨에 기록한다. |
