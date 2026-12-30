ARG AIRFLOW_BASE_IMAGE=final-project/airflow:3.4.0-ubuntu24.04
FROM ${AIRFLOW_BASE_IMAGE}
USER root
RUN apt-get update && apt-get install -y --no-install-recommends openssh-client \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir mlflow-skinny==3.18.0 boto3==1.44.13 lightgbm==4.7.0 \
        redis==7.4.1 kubernetes==37.0.3 && pip check
WORKDIR /opt/mlo
COPY ml ml
COPY libs libs
COPY scripts scripts
COPY data-pipeline/reco data-pipeline/reco
COPY data-pipeline/data06/redis_connection.py data-pipeline/data06/redis_connection.py
COPY data-pipeline/data06/export_retraining.py data-pipeline/data06/prepare_retraining.py data-pipeline/data06/collect_retraining.py data-pipeline/data06/retraining_boundary.py data-pipeline/data06/split_retraining.py data-pipeline/data06/completion_guard.py data-pipeline/data06/
COPY data-pipeline/audit_2pct.py data-pipeline/config*.json data-pipeline/
# Both training and the scheduler validate these exact sources (CHECKER_FILES).
COPY data-pipeline/data06/event_schema.py data-pipeline/data06/
COPY data-pipeline/data09/daily_quality_batch.py data-pipeline/data09/quality_gate.py data-pipeline/data09/quality_summary.py data-pipeline/data09/verify_tools.py data-pipeline/data09/
COPY data-pipeline/data09/events_contract.yaml data-pipeline/data09/required_event_checks.txt data-pipeline/data09/local-limits.json data-pipeline/data09/
COPY mlops/*.py mlops/
ENV PYTHONPATH=/opt/mlo:/opt/mlo/data-pipeline
USER ubuntu
RUN python -B -c 'from ml.retraining.parquet_quality import checker_metadata, shared_checker_root; checker_metadata(shared_checker_root())'
