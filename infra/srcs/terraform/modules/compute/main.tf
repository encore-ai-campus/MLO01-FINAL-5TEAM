terraform {
  required_version = ">= 1.11, < 2.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.68"
    }
  }
}

variable "ami_id" {
  type = string
  validation {
    condition     = can(regex("^ami-[0-9a-f]+$", var.ami_id))
    error_message = "확인한 Ubuntu x86_64 AMI ID를 설정하세요."
  }
}
variable "nodes" { type = map(object({ role = string, instance_type = string, root_gib = number })) }
variable "instance_profiles" {
  type        = map(string)
  default     = {}
  nullable    = false
  description = "Optional EC2 instance profile names keyed by node. Unlisted nodes have no profile."
}
variable "subnet_ids" { type = map(string) }
variable "sg_ids" { type = map(string) }
variable "extra_sg_ids" {
  description = "Additional security group IDs by node, alongside the private and role groups."
  type        = map(list(string))
  default     = {}
  nullable    = false
  validation {
    condition     = length(setsubtract(keys(var.extra_sg_ids), keys(var.nodes))) == 0
    error_message = "Each extra security group assignment must refer to an existing node."
  }
}
variable "key_name" { type = string }
data "aws_ec2_instance_type" "shape" {
  for_each      = toset([for node in var.nodes : node.instance_type])
  instance_type = each.key
}
locals {
  # The provider can leave unassigned profiles unknown until apply.
  profiles = { for name in keys(var.nodes) : name => lookup(var.instance_profiles, name, null) }
}
resource "aws_instance" "this" {
  for_each                    = var.nodes
  ami                         = var.ami_id
  instance_type               = each.value.instance_type
  subnet_id                   = var.subnet_ids["private_a"]
  vpc_security_group_ids      = concat([var.sg_ids.private, var.sg_ids[each.value.role]], lookup(var.extra_sg_ids, each.key, []))
  key_name                    = var.key_name
  iam_instance_profile        = local.profiles[each.key]
  associate_public_ip_address = false
  user_data                   = "#cloud-config\n${jsonencode({ hostname = each.key, manage_etc_hosts = true })}"
  root_block_device {
    volume_type           = "gp3"
    volume_size           = each.value.root_gib
    encrypted             = true
    delete_on_termination = false
  }
  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
  dynamic "credit_specification" {
    for_each = startswith(each.value.instance_type, "t") ? [1] : []
    content { cpu_credits = "standard" }
  }
  tags = { Name = each.key, Role = each.value.role, Node = each.key }
}
output "instances" {
  value = { for name, n in aws_instance.this : name => {
    id                  = n.id, role = var.nodes[name].role, private_ip = n.private_ip,
    subnet_id           = n.subnet_id, instance_type = n.instance_type, availability_zone = n.availability_zone,
    expected_vcpus      = data.aws_ec2_instance_type.shape[var.nodes[name].instance_type].default_vcpus
    expected_memory_gib = data.aws_ec2_instance_type.shape[var.nodes[name].instance_type].memory_size / 1024
  } }
}
output "instance_profiles" {
  value = local.profiles
}
output "security_group_ids" {
  value = { for name, node in aws_instance.this : name => node.vpc_security_group_ids }
}
