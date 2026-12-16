FROM python:3.12-slim

RUN pip install --no-cache-dir "mlflow==3.18.0" "psycopg[binary]==3.3.9" boto3

ENV HOME=/tmp
WORKDIR /tmp
USER 10001:10001
ENTRYPOINT ["mlflow", "server"]
