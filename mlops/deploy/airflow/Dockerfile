FROM final-project/airflow:3.4.0-ubuntu24.04
USER root
RUN pip install --no-cache-dir mlflow-skinny==3.18.0 boto3==1.44.13 lightgbm==4.7.0 && pip check
WORKDIR /opt/mlo
COPY ml ml
COPY libs libs
COPY scripts scripts
COPY data-pipeline/reco data-pipeline/reco
COPY data-pipeline/audit_2pct.py data-pipeline/config*.json data-pipeline/
COPY mlops/*.py mlops/
ENV PYTHONPATH=/opt/mlo:/opt/mlo/data-pipeline
USER ubuntu
