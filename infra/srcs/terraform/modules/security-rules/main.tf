terraform {
  required_version = ">= 1.11, < 2.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.68"
    }
  }
}

variable "ingress" {
  type    = map(object({ group_id = string, peer_id = string, port = number, to_port = optional(number), protocol = optional(string, "tcp") }))
  default = {}
}
variable "egress" {
  type    = map(object({ group_id = string, peer_id = string, port = number, to_port = optional(number), protocol = optional(string, "tcp") }))
  default = {}
}
variable "public_ingress" {
  type    = map(object({ group_id = string, cidr = string, port = number, to_port = optional(number), protocol = optional(string, "tcp") }))
  default = {}
}
variable "public_egress" {
  type    = map(object({ group_id = string, cidr = string, port = number, to_port = optional(number), protocol = optional(string, "tcp") }))
  default = {}
}
variable "prefix_egress" {
  description = "AWS managed prefix lists, for example the regional S3 gateway endpoint."
  type        = map(object({ group_id = string, prefix_list_id = string, port = number, to_port = optional(number), protocol = optional(string, "tcp") }))
  default     = {}
}
locals {
  all_rules = [for r in concat(values(var.ingress), values(var.egress), values(var.public_ingress), values(var.public_egress), values(var.prefix_egress)) : {
    protocol = r.protocol
    port     = tonumber(r.port)
    to_port  = tonumber(coalesce(r.to_port, r.port))
  }]
}
resource "terraform_data" "validate" {
  lifecycle {
    precondition {
      condition     = alltrue([for r in local.all_rules : contains(["tcp", "udp"], r.protocol) && r.port >= 1 && r.port <= 65535 && floor(r.port) == r.port && r.to_port >= r.port && r.to_port <= 65535 && floor(r.to_port) == r.to_port])
      error_message = "Rules require tcp/udp and an integer port range within 1..65535."
    }
  }
}
resource "aws_vpc_security_group_ingress_rule" "peer" {
  for_each                     = var.ingress
  security_group_id            = each.value.group_id
  referenced_security_group_id = each.value.peer_id
  ip_protocol                  = each.value.protocol
  from_port                    = each.value.port
  to_port                      = coalesce(each.value.to_port, each.value.port)
  description                  = each.key
}
resource "aws_vpc_security_group_egress_rule" "peer" {
  for_each                     = var.egress
  security_group_id            = each.value.group_id
  referenced_security_group_id = each.value.peer_id
  ip_protocol                  = each.value.protocol
  from_port                    = each.value.port
  to_port                      = coalesce(each.value.to_port, each.value.port)
  description                  = each.key
}
resource "aws_vpc_security_group_ingress_rule" "public" {
  for_each          = var.public_ingress
  security_group_id = each.value.group_id
  cidr_ipv4         = each.value.cidr
  ip_protocol       = each.value.protocol
  from_port         = each.value.port
  to_port           = coalesce(each.value.to_port, each.value.port)
  description       = each.key
}
resource "aws_vpc_security_group_egress_rule" "public" {
  for_each          = var.public_egress
  security_group_id = each.value.group_id
  cidr_ipv4         = each.value.cidr
  ip_protocol       = each.value.protocol
  from_port         = each.value.port
  to_port           = coalesce(each.value.to_port, each.value.port)
  description       = each.key
}
output "ingress" { value = var.ingress }
output "egress" { value = var.egress }
output "public_ingress" { value = var.public_ingress }
resource "aws_vpc_security_group_egress_rule" "prefix" {
  for_each          = var.prefix_egress
  security_group_id = each.value.group_id
  prefix_list_id    = each.value.prefix_list_id
  ip_protocol       = each.value.protocol
  from_port         = each.value.port
  to_port           = coalesce(each.value.to_port, each.value.port)
  description       = each.key
}
