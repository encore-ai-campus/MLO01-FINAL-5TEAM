import os

from airflow.sdk import DAG
from mlops.retraining_dag import configured_dag

common_model_retraining: DAG = configured_dag(os.environ["MLO_TRAINING_WORKER"])
