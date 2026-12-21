FROM spark:4.2.0-scala2.13-java21-python3-ubuntu AS spark_distribution
# data_runtime already contains the connectors and the current delta_paths module.
FROM data_runtime
RUN test -s /opt/data06/delta_paths.py && test -s /opt/data06/reco/kafka_replay.py
COPY --from=spark_distribution /opt/entrypoint.sh /opt/entrypoint.sh
RUN apt-get update && apt-get install -y --no-install-recommends tini gosu \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 185 --gid 0 --home-dir /opt/spark/work-dir --no-create-home spark \
    && install -d -o 185 -g 0 -m 0775 /opt/spark/work-dir
ENV HOME=/opt/spark/work-dir
WORKDIR /opt/spark/work-dir
USER 185:0
ENTRYPOINT ["/opt/entrypoint.sh"]
