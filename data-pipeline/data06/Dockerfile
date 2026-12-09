FROM spark:4.2.0-scala2.13-java21-python3-ubuntu AS spark_distribution
FROM python:3.12-slim-bookworm
COPY --from=spark_distribution /opt/spark /opt/spark
COPY --from=spark_distribution /opt/java/openjdk /opt/java/openjdk
ENV JAVA_HOME=/opt/java/openjdk SPARK_HOME=/opt/spark PYSPARK_PYTHON=/usr/local/bin/python3
ENV PATH=/opt/java/openjdk/bin:/opt/spark/bin:$PATH
ENV PYTHONPATH=/opt/data06-python:/opt/data06:/opt:/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.9-src.zip
RUN apt-get update && apt-get install -y --no-install-recommends procps && rm -rf /var/lib/apt/lists/*
RUN python3 -m pip install --no-cache-dir --target /opt/data06-python redis==7.4.1 confluent-kafka==2.16.1 prometheus-client==0.24.1 \
    numpy==2.2.6 pandas==2.2.3 pyarrow==26.0.1 protobuf==6.33.5
RUN python3 -m pip install --no-cache-dir --no-deps --target /opt/data06-python delta-spark==4.4.1
COPY data-pipeline/data06/ivy.xml data-pipeline/data06/event_schema.py data-pipeline/data06/stream.py data-pipeline/data06/refined.py data-pipeline/data06/spark_decision.py data-pipeline/data06/feedback.py data-pipeline/data06/recover_redis.py data-pipeline/data06/bootstrap_redis.py data-pipeline/data06/redis_contract.py data-pipeline/data06/redis_kafka.py data-pipeline/data06/recent_actions.py data-pipeline/data06/tool_kafka.py data-pipeline/data06/delta_contract.py data-pipeline/data06/feature_history.py data-pipeline/data06/october_price_bands.py /opt/data06/
COPY data-pipeline/data06/online_features/__init__.py data-pipeline/data06/online_features/daily_interest.py data-pipeline/data06/online_features/interest.py data-pipeline/data06/online_features/interest_storage.py /opt/data06/online_features/
COPY data-pipeline/data06/user_state_storage.py data-pipeline/data06/rewrite_storage_legacy.py /opt/data06/
COPY data-pipeline/data06/replay_policy.py data-pipeline/data06/redis_connection.py data-pipeline/data06/redis_sample.py /opt/data06/
COPY libs/ /opt/data06/libs/
COPY data-pipeline/data06/checkpoint_paths.py /opt/data06/
COPY data-pipeline/data06/feedback_storage.py /opt/data06/
COPY data-pipeline/data06/session_lifecycle.py /opt/data06/
COPY data-pipeline/data06/spark_memory.py /opt/data06/
COPY data-pipeline/data06/redis_recovery_ready.py data-pipeline/data06/verify_redis_restart.py /opt/data06/
COPY data-pipeline/reco/__init__.py data-pipeline/reco/replay_status.py data-pipeline/reco/replay_parquet.py data-pipeline/reco/replay_resume.py data-pipeline/reco/replay_boundaries.py /opt/data06/reco/
COPY data-pipeline/scripts/start_replay.sh data-pipeline/scripts/start_rehearsal.sh data-pipeline/scripts/start_long_replay.sh /opt/data06/scripts/

COPY data-pipeline/data06/session_feature_tables.py data-pipeline/data06/migrate_session_feature.py /opt/data06/
