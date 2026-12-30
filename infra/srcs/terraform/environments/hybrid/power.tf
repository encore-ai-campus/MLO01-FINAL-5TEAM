variable "hybrid_power" {
  description = "Optional Airflow controller and per-boot runtime guard. Only opt in an exclusively dedicated bastion."
  type = object({
    principal_arn     = string
    max_minutes       = number
    dedicated_bastion = optional(bool, false)
  })
  default = null
}

module "power" {
  source      = "../../modules/power"
  count       = var.hybrid_power == null ? 0 : 1
  account_id  = var.account_id
  region      = var.region
  target      = "training"
  instance_id = module.nodes.instances["training"].id
  config      = var.hybrid_power
}

output "power_control" {
  value = one(module.power[*].control)
}
