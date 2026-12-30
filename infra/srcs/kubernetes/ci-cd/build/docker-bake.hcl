// Run from the repository root through build.sh. No publish or deploy outputs.
variable "CI_REVISION" {
  default = ""
}
variable "CI_IMAGE_REPO" {
  default = "team5-ci-local"
}
function "image" {
  params = [role]
  result = "${CI_IMAGE_REPO}:${role}-sha-${substr(CI_REVISION, 0, 7)}"
}
target "_common" {
  platforms = ["linux/amd64"]
  labels = { "org.opencontainers.image.revision" = CI_REVISION }
}

target "frontend" {
  inherits = ["_common"]
  context = "web"
  tags = [image("web")]
}

target "conversion-worker" {
  inherits = ["_common"]
  context = "web/recommendation_api"
  dockerfile = "Dockerfile.worker"
  tags = [image("conversion-worker")]
}

target "api-base" {
  inherits = ["_common"]
  context = "web/recommendation_api"
  contexts = {
    feature_reader = "data-pipeline/data06"
    recommendation_model = "ml/rec_model"
  }
}

target "backend" {
  inherits = ["_common"]
  context = "."
  dockerfile = "web/recommendation_api/Dockerfile.chat"
  contexts = { api-base = "target:api-base" }
  args = { API_IMAGE = "api-base" }
  tags = [image("api")]
}

target "airflow-runtime" {
  context = "infra/srcs/support/compatibility"
  target = "airflow"
}

target "ml-base" {
  context = "."
  dockerfile = "mlops/deploy/airflow/Dockerfile"
  contexts = { airflow_runtime = "target:airflow-runtime" }
  args = { AIRFLOW_BASE_IMAGE = "airflow_runtime" }
}

target "ml" {
  inherits = ["_common"]
  context = "infra/srcs/kubernetes/ci-cd/ml"
  contexts = { ml_base = "target:ml-base" }
  args = { ML_BASE_IMAGE = "ml_base" }
  // Airflow worker releases identify the full Git commit.
  tags = ["${CI_IMAGE_REPO}:ml-train-sha-${CI_REVISION}"]
}

target "airflow" {
  inherits = ["_common"]
  context = "."
  dockerfile = "infra/srcs/kubernetes/airflow/Dockerfile.control"
  contexts = { airflow_runtime = "target:airflow-runtime" }
  tags = [image("airflow-control")]
}

target "airflow-task" {
  inherits = ["_common"]
  context = "."
  dockerfile = "infra/srcs/kubernetes/airflow/Dockerfile.task"
  contexts = { airflow_runtime = "target:airflow-runtime" }
  tags = [image("airflow-task")]
}

target "data-runtime" {
  context = "."
  dockerfile = "data-pipeline/data06/Dockerfile"
  target = "data_runtime"
}

target "redis-consumer" {
  inherits = ["_common"]
  context = "."
  dockerfile = "data-pipeline/data06/Dockerfile"
  tags = [image("data06")]
}

target "spark" {
  inherits = ["_common"]
  context = "infra/srcs/kubernetes/delta"
  contexts = { data_runtime = "target:data-runtime" }
  tags = [image("spark-stream")]
}

target "day-close" {
  inherits = ["_common"]
  context = "infra/srcs/kubernetes/day-close"
  contexts = {
    spark_runtime = "target:spark"
    team-dev = "."
  }
  tags = [image("daily-batch")]
}

// The November experiment checks a patch against a specific base digest.
target "spark-decision" {
  inherits = ["_common"]
  context = "infra/srcs/kubernetes/overlays/spark-nov-full"
  tags = [image("spark-decision")]
}

target "mlflow" {
  inherits = ["_common"]
  context = "mlops/deploy/mlflow"
  tags = [image("mlflow")]
}
