# test_proxy.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_frontend/files/frontend-envoy/test_proxy.py](../../../../../../../srcs/ansible/roles/cloud_frontend/files/frontend-envoy/test_proxy.py) |
| 시그니처 | `<module>`, `def docker(*args, source=...)`, `def main()`, `def main.start(*args)`, `def main.probe(proxy, *servers)` |
| 파라미터 | `args`, `source`, `proxy`, `servers` |
| 호출 | `Path`, `main`, `subprocess.run`, `docker`, `next`, `os.environ.get`, `print`, `probe`, `proxies.append`, `reversed`, `start`, `str`, `subprocess.check_output`, `time.sleep`, `uuid.uuid4`, `yaml.safe_load_all`, `containers.append` |
| 기능 | 격리된 Docker에서 헤더 전달, 프론트 장애와 준비 상태 복구를 확인한다. |
