# kubernetes/overlays/spark-nov-full/Dockerfile

| 항목 | 내용 |
|---|---|
| 경로 | [Dockerfile](../../../../../srcs/kubernetes/overlays/spark-nov-full/Dockerfile) |
| 시그니처 | `FROM` · `WORKDIR` · `COPY` · `RUN` |
| 파라미터 | 선언된 입력 없음 |
| 호출 | `seonghyeonjo2/final-project:spark-stream-sha-38d0e69@sha256:d1ac1ad1593233ff98f5f6bcf374966c84374a7a6201fa3aaff854e369098000` · `runtime` · `python:3.12-bookworm@sha256:d1f53c761efb83cc3c238a8ee02e85384c7482f2b282fcbc817e5a38e3d55cd7` · `patcher` · `--from=runtime` · `/opt/data06/refined.py` · `/opt/data06/spark_decision.py` · `decision.patch` · `sed` · `--from=patcher` · `/src/refined.py` · `/src/spark_decision.py` · `executor.yaml` · `runtime.sha256` · `sha256sum` |
| 기능 | spark-nov-full의 서비스 또는 컨테이너 이미지의 빌드·실행 구성을 정의한다. |
