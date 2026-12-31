FROM spark:4.2.0-scala2.13-java21-python3-ubuntu AS spark_distribution
FROM python:3.12-slim-bookworm AS runtime_base
COPY --from=spark_distribution /opt/spark /opt/spark
COPY --from=spark_distribution /opt/java/openjdk /opt/java/openjdk
ENV JAVA_HOME=/opt/java/openjdk SPARK_HOME=/opt/spark PYSPARK_PYTHON=/usr/local/bin/python3
ENV PATH=/opt/java/openjdk/bin:/opt/spark/bin:$PATH
ENV PYTHONPATH=/opt/data06-python:/opt/data06:/opt:/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.9-src.zip
RUN apt-get update && apt-get install -y --no-install-recommends procps postgresql-client && rm -rf /var/lib/apt/lists/*
COPY data-pipeline/data06/requirements-runtime.txt /opt/data06/requirements-runtime.txt
RUN python3 -m pip install --no-cache-dir --target /opt/data06-python -r /opt/data06/requirements-runtime.txt
RUN python3 -m pip install --no-cache-dir --no-deps --target /opt/data06-python delta-spark==4.4.1
COPY data-pipeline/data06/ivy.xml /opt/data06/ivy.xml

# Shared by the Redis consumer, streaming, replay and daily batch images.
# Resolve at build time so the runtime smoke test needs no external network.
FROM runtime_base AS connectors
RUN set -eu; \
    touch /tmp/resolve.py; \
    spark-submit --master 'local[1]' \
        --conf spark.jars.ivy=/tmp/ivy \
        --conf spark.jars.ivySettings=/opt/data06/ivy.xml \
        --packages io.delta:delta-spark_2.13:4.4.1,org.apache.spark:spark-sql-kafka-0-10_2.13:4.2.0,org.apache.hadoop:hadoop-aws:3.5.0,software.amazon.awssdk:bundle:2.35.4 \
        /tmp/resolve.py; \
    mkdir /resolved; \
    for jar in /tmp/ivy/jars/*.jar; do \
        artifact=${jar##*/}; filename=${artifact#*_}; \
        module=$(printf '%s\n' "$filename" | sed -E 's/-[0-9]+\.[0-9].*\.jar$//'); \
        if ! ls "$SPARK_HOME/jars/$module"-[0-9]*.jar >/dev/null 2>&1; then cp "$jar" "/resolved/$filename"; fi; \
    done

FROM runtime_base AS data_runtime
COPY --from=connectors /resolved/ /opt/spark/jars/
COPY data-pipeline/data06/ivy.xml data-pipeline/data06/event_schema.py data-pipeline/data06/stream.py data-pipeline/data06/refined.py data-pipeline/data06/spark_decision.py data-pipeline/data06/feedback.py data-pipeline/data06/recover_redis.py data-pipeline/data06/bootstrap_redis.py data-pipeline/data06/redis_contract.py data-pipeline/data06/redis_kafka.py data-pipeline/data06/recent_actions.py data-pipeline/data06/tool_kafka.py data-pipeline/data06/delta_contract.py data-pipeline/data06/feature_history.py data-pipeline/data06/october_price_bands.py /opt/data06/
COPY data-pipeline/data06/online_features/__init__.py data-pipeline/data06/online_features/daily_interest.py data-pipeline/data06/online_features/interest.py data-pipeline/data06/online_features/interest_storage.py /opt/data06/online_features/
COPY data-pipeline/data06/user_state_storage.py data-pipeline/data06/rewrite_storage_legacy.py /opt/data06/
COPY data-pipeline/data06/replay_policy.py data-pipeline/data06/redis_connection.py data-pipeline/data06/redis_sample.py /opt/data06/
COPY libs/ /opt/data06/libs/
COPY data-pipeline/data06/checkpoint_paths.py /opt/data06/
COPY data-pipeline/data06/delta_paths.py /opt/data06/
COPY data-pipeline/data06/feedback_storage.py data-pipeline/data06/migrate_feedback.py /opt/data06/
COPY data-pipeline/data06/session_lifecycle.py data-pipeline/data06/verification_session.py /opt/data06/
COPY data-pipeline/data06/delta_memory.py data-pipeline/data06/spark_memory.py /opt/data06/
COPY data-pipeline/data06/redis_recovery_ready.py data-pipeline/data06/verify_redis_restart.py /opt/data06/
COPY data-pipeline/reco/__init__.py data-pipeline/reco/replay_status.py data-pipeline/reco/replay_parquet.py data-pipeline/reco/kafka_replay.py data-pipeline/reco/replay_resume.py data-pipeline/reco/replay_boundaries.py data-pipeline/reco/replay_control.py data-pipeline/reco/replay_reader.py data-pipeline/reco/replay_redis.py /opt/data06/reco/
COPY data-pipeline/scripts/start_replay.sh data-pipeline/scripts/start_rehearsal.sh data-pipeline/scripts/start_long_replay.sh /opt/data06/scripts/

COPY data-pipeline/data06/session_feature_tables.py data-pipeline/data06/migrate_session_feature.py /opt/data06/
COPY data-pipeline/data06/verify_image_runtime.py /opt/data06/verify_image_runtime.py
RUN sed -i 's/\r$//' /opt/data06/scripts/*.sh && chmod 0755 /opt/data06/scripts/*.sh
COPY data-pipeline/data06/web_analysis.py /opt/data06/
ENV PYTHONDONTWRITEBYTECODE=1

FROM data_runtime AS consumer
COPY data-pipeline/data06/live_recovery.py data-pipeline/data06/live_decision.py /opt/data06/
COPY data-pipeline/data09/exploration_collector.py data-pipeline/data09/bandit_counts.py data-pipeline/data09/recommendation_metrics.py /opt/data09/
COPY infra/srcs/kubernetes/prometheus/redis_lag.py /opt/monitoring/redis_lag.py
