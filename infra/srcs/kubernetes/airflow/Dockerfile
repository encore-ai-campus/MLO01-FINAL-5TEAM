FROM team5/airflow-dev:0331c73
USER root
RUN pip install --no-cache-dir --constraint /opt/stack/constraints.txt \
        'apache-airflow==3.4.0' 'apache-airflow-providers-cncf-kubernetes==10.25.0' \
    && pip check
USER ubuntu
