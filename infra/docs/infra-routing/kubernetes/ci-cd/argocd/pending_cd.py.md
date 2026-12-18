# 대기 배포 후보 저장과 재검사

| 항목 | 내용 |
|---|---|
| 경로 | [pending_cd.py](../../../../../srcs/kubernetes/ci-cd/argocd/pending_cd.py) |
| 시그니처 | `def read(path)` · `def digest(value)` · `def settings()` · `def revision()` · `def dev()` · `def atomic_write(path, data)` · `def validate(record)` · `def expired(record, now)` · `def take(root, out, now)` · `def prepare(root, out, now, source_build)` · `def verify(out, now)` · `def restore_approval(out, now)` · `def save(root, out, now)` · `def main()` |
| 파라미터 | `path` · `value` · `data` · `record` · `now` · `root` · `out` · `source_build` |
| 호출 | `Path` · `main` · `str` · `sys.exit` · `sys.path.insert` · `type` · `json.loads` · `path.read_bytes` · `hashlib.sha256` · `json.dumps` · `digest` · `os.getenv` · `ValueError` · `subprocess.check_output` · `success.COMMIT.fullmatch` · `dict` · `len` · `handle.close` · `handle.fileno` · `handle.flush` · `handle.write` · `os.fsync` · `os.replace` · `temp.unlink` · `tempfile.NamedTemporaryFile` · `candidate.keys` · `set` · `atomic_write` · `dev` · `expired` · `path.exists` · `path.unlink` · `print` · `read` · `revision` · `settings` · `validate` · `all` · `record.update` · `verify` · `any` · `approved.get` · `binding.items` · `datetime.fromisoformat` · `datetime.now` · `discord_approval.load_request` · `discord_approval.verify` · `record.get` · `timestamp.timestamp` · `argparse.ArgumentParser` · `int` · `parser.add_argument` · `parser.parse_args` · `prepare` · `restore_approval` · `save` · `success.require_mount` · `take` · `time.time` |
| 기능 | 기존 CD 볼륨에 변경 전 대기 후보를 저장한다. 예약 실행이 후보를 꺼내면 dev 커밋, 계획, 설정 및 승인 유효성을 재검사한다. |
