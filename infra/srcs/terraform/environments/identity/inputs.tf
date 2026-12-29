variable "oidc_context" {
  type     = object({ account_id = string, region = string, domain = string, bucket = string })
  nullable = false
  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id)) && var.oidc_context.account_id == var.account_id && var.region == "ap-northeast-2" && var.oidc_context.region == var.region && can(regex("^d[a-z0-9]+[.]cloudfront[.]net$", var.oidc_context.domain)) && can(regex("^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$", var.oidc_context.bucket))
    error_message = "Expected OIDC state from this Seoul account, a CloudFront hostname and a dedicated data bucket."
  }
}

variable "identity_services" {
  type        = set(string)
  nullable    = false
  description = "Only the named workload accounts get roles."
  validation {
    condition     = length(var.identity_services) > 0 && length(setsubtract(var.identity_services, local.supported)) == 0
    error_message = "Select at least one service from the identity allowlist."
  }
}

variable "identity_scope" {
  type = object({
    run                 = string
    trial               = string
    feedback_run        = optional(string, "feedback-bronze-1216")
    feedback_checkpoint = optional(string, "feedback-6ac79500")
    fallback_versions   = optional(set(string), [])
    serving             = optional(map(list(object({ trial = string, version = string }))), {})
  })
  nullable = false
  validation {
    condition     = alltrue([for v in concat([var.identity_scope.run, var.identity_scope.trial, var.identity_scope.feedback_run, var.identity_scope.feedback_checkpoint], flatten([for versions in values(var.identity_scope.serving) : [for v in versions : [v.trial, v.version]]])) : can(regex("^[A-Za-z0-9][A-Za-z0-9._:+-]{0,127}$", v))]) && !contains(["base", "current"], var.identity_scope.run) && alltrue([for k, versions in var.identity_scope.serving : contains(["rec_model", "conversion_model"], k) && length(versions) > 0]) && alltrue([for v in var.identity_scope.fallback_versions : can(regex("^pop-[0-9]{8}T000000Z-r[1-9][0-9]*$", v))])
    error_message = "Use approved single-component IDs, named model versions and valid popularity versions. No wildcard or path is permitted."
  }
}
