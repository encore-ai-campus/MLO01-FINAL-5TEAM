terraform {
  required_version = ">= 1.11, < 2.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.68"
    }
  }
}

variable "name" { type = string }
variable "display_name" {
  description = "Optional Name-tag prefix; changing it preserves security group identity."
  type        = string
  default     = null
}
variable "vpc_id" { type = string }
variable "roles" { type = set(string) }
resource "aws_security_group" "this" {
  for_each    = var.roles
  name        = "${var.name}-${each.key}"
  description = "Role ${each.key}"
  vpc_id      = var.vpc_id
  # 규칙은 workload의 독립 리소스가 소유한다.
  tags = { Name = "${coalesce(var.display_name, var.name)}-${each.key}", Role = each.key }
}
output "ids" { value = { for role, sg in aws_security_group.this : role => sg.id } }
