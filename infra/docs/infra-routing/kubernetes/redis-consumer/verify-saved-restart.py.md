# kubernetes/redis-consumer/verify-saved-restart.py

| 항목 | 내용 |
|---|---|
| 경로 | [verify-saved-restart.py](../../../../srcs/kubernetes/redis-consumer/verify-saved-restart.py) |
| 시그니처 | `def load_boundary(content)` · `def check_saved_state(manifests, armed=...)` · `def main(path=...)` |
| 파라미터 | `content` · `manifests` · `armed` · `path` |
| 호출 | `main` · `ValueError` · `json.loads` · `sorted` · `validate_manifest` · `client.connection_pool.disconnect` · `client.pipeline` · `compare` · `connect_redis` · `datetime.now` · `expected.keys` · `marker.get` · `markers.append` · `pipe.execute` · `pipe.execute_command` · `pipe.hgetall` · `pipe.hset` · `pipe.info` · `pipe.multi` · `pipe.scan_iter` · `pipe.watch` · `set` · `check_saved_state` · `load_boundary` · `path.is_file` · `path.read_bytes` · `print` · `time.sleep` |
| 기능 | Publish Redis readiness after a verified, saved-state restart. |
