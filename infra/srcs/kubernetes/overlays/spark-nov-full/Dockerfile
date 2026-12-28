# Keep the running driver's Spark, Python and connector versions.
FROM seonghyeonjo2/final-project:spark-stream-sha-38d0e69@sha256:d1ac1ad1593233ff98f5f6bcf374966c84374a7a6201fa3aaff854e369098000 AS runtime
FROM python:3.12-bookworm@sha256:d1f53c761efb83cc3c238a8ee02e85384c7482f2b282fcbc817e5a38e3d55cd7 AS patcher
WORKDIR /src
COPY --from=runtime /opt/data06/refined.py /opt/data06/spark_decision.py ./
COPY decision.patch /tmp/decision.patch
RUN sed -i 's/\r$//' refined.py spark_decision.py \
    && git apply --no-index /tmp/decision.patch \
    && python -m py_compile refined.py spark_decision.py

FROM runtime
COPY --from=patcher /src/refined.py /src/spark_decision.py /opt/data06/
COPY executor.yaml runtime.sha256 /opt/decision-fast/
RUN sha256sum -c /opt/decision-fast/runtime.sha256
