variable "network" {
  description = "Injected by infra.sh from the network state."
  type = object({
    account_id     = string
    region         = string
    vpc_id         = string
    subnet_ids     = map(string)
    sg_ids         = map(string)
    route_table_id = string
    az             = string
  })
  validation {
    condition     = var.network.account_id == var.account_id && var.network.region == var.region && can(regex("^vpc-", var.network.vpc_id))
    error_message = "Network state does not match the selected account and region."
  }
}
variable "ami_id" { type = string }
variable "key_name" { type = string }
variable "data_bucket" {
  type        = string
  default     = null
  description = "Optional dedicated S3 bucket. Omit until storage is ready."
  validation {
    condition     = var.data_bucket == null ? true : can(regex("^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$", var.data_bucket))
    error_message = "Specify a single dedicated S3 bucket name."
  }
}
variable "sizes" {
  type = map(object({ instance_type = string, root_gib = number }))
  default = {
    controlplane = { instance_type = "c5a.xlarge", root_gib = 30 }
    workers      = { instance_type = "m5a.xlarge", root_gib = 50 }
    primary      = { instance_type = "r5a.large", root_gib = 50 }
    replicas     = { instance_type = "t3.small", root_gib = 50 }
    kafka        = { instance_type = "m5a.large", root_gib = 50 }
  }
}
