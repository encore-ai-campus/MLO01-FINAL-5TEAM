FROM rec-mlflow:3.18.0
USER root
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir lightgbm==4.7.0 psutil
USER 10001:10001
