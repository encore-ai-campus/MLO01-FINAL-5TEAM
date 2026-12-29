# Relative object keys only. The caller supplies IDs, never IAM expressions.
locals {
  scope       = var.identity_scope
  run         = local.scope.run
  trial       = local.scope.trial
  checkpoints = "checkpoints/data08-crossvm"
  layers      = [for layer in ["bronze/shop_events", "silver/shop_events", "gold/session_features"] : "${layer}/${local.run}"]
  feedback    = "silver/shop_events/${local.scope.feedback_run}"
  fallback    = "fallback/${local.run}"
  close       = "day-close/${local.run}"
  quality     = ["quality/${local.run}/*", "${local.close}/*/r*/quality-*.json"]
  models      = ["rec_model", "conversion_model"]
  production  = [for m in local.models : "models/retraining/${m}"]
  candidate   = [for m in local.models : "trials/${local.trial}/${m}"]
  files = {
    rec_model        = ["manifest.json", "ranker.txt", "feature_schema.json", "policy.json", "serving-selection.json", "ranking-comparison.json"]
    conversion_model = ["purchase.json"]
  }
  serving = flatten([for m, versions in local.scope.serving : concat(
    ["models/retraining/${m}/current.json"],
    [for v in versions : [for f in lookup(local.files, m, []) : "trials/${v.trial}/${m}/bundles/${v.version}/${f}"]]
  )])
  popularity = length(local.scope.fallback_versions) == 0 ? [] : concat(
    ["${local.fallback}/manifest.json"],
    flatten([for v in local.scope.fallback_versions : ["${local.fallback}/${v}/popular.json", "${local.fallback}/${v}/popular.json.sha256"]])
  )
  # dirs are read/write Spark or artifact roots. Only Spark commit and checkpoint roots get DeleteObject.
  grants = {
    delta-loader = {
      temp = concat(local.layers, ["${local.checkpoints}/layered-delta-v1/split/${local.run}/delta-checkpoint"])
    }
    spark-decision = { temp = ["${local.checkpoints}/split/${local.run}/decision-spark-checkpoint"] }
    live-decision  = { temp = ["${local.checkpoints}/live-inline-v2/split/${local.run}/decision-spark-checkpoint"] }
    feedback-loader = { temp = [
      "${local.feedback}/bronze_feedback", "${local.feedback}/logs",
      "${local.checkpoints}/${local.scope.feedback_checkpoint}/feedback/${local.scope.feedback_run}/checkpoint"
    ] }
    redis-rebuild = { source = concat(local.layers, ["${local.close}"]) }
    day-close = {
      source = slice(local.layers, 0, 2)
      temp   = ["${local.close}/*/r*/interest"]
      update = ["${local.close}/manifest.json", "${local.close}/*/r*/quality-*.json", "${local.close}/*/r*/fallback-*.json",
      "${local.fallback}/manifest.json", "${local.fallback}/pop-*/popular.json", "${local.fallback}/pop-*/popular.json.sha256"]
    }
    quality-read = { read = local.quality }
    training-register = {
      read   = concat(local.quality, local.serving, [for p in local.production : "${p}/current.json"])
      update = concat([for p in local.candidate : "${p}/*"], [for p in local.production : "${p}/training-cutoffs/*"])
    }
    model-promote = {
      read   = concat(local.serving, [for p in local.candidate : "${p}/*"])
      update = flatten([for p in local.production : ["${p}/current.json", "${p}/history/*.json", "${p}/operations/${local.trial}/*"]])
    }
    mlflow-artifact = { dirs = ["rec"] }
    backend-read    = { read = concat(local.serving, local.popularity) }
  }
}
