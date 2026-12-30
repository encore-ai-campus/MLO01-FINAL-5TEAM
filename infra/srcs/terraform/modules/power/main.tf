terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.68"
    }
  }
}

variable "account_id" { type = string }
variable "region" { type = string }
variable "instance_id" { type = string }
variable "target" {
  type = string
  validation {
    condition     = contains(["training", "bastion"], var.target)
    error_message = "Only hybrid training or its dedicated bastion is supported."
  }
}
variable "config" {
  type = object({
    principal_arn = string
    max_minutes   = number
  })
  validation {
    condition     = can(regex("^arn:aws:iam::${var.account_id}:(role|user)/([A-Za-z0-9+=,.@_-]+/)*[A-Za-z0-9+=,.@_-]+$", var.config.principal_arn))
    error_message = "Provide the exact same-account Airflow role or user ARN. No wildcard or account root."
  }
  validation {
    condition     = var.config.max_minutes >= 1 && floor(var.config.max_minutes) == var.config.max_minutes
    error_message = "Set a positive whole number of minutes."
  }
}

locals {
  name = "mlo430-hybrid-${var.target}"
  arn  = "arn:aws:ec2:${var.region}:${var.account_id}:instance/${var.instance_id}"
  describe = {
    Effect    = "Allow"
    Action    = ["ec2:DescribeInstances"]
    Resource  = "*"
    Condition = { StringEquals = { "aws:RequestedRegion" = var.region } }
  }
  stop = {
    Effect   = "Allow"
    Action   = ["ec2:StopInstances"]
    Resource = local.arn
    Condition = { StringEquals = {
      "ec2:ResourceTag/Project" = "mlo430"
      "ec2:ResourceTag/Mode"    = var.target == "training" ? "hybrid" : "bastion"
      "ec2:ResourceTag/Role"    = var.target
    } }
  }
}

resource "aws_iam_role" "airflow" {
  name = "${local.name}-power"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { AWS = var.config.principal_arn }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "airflow" {
  name = "power"
  role = aws_iam_role.airflow.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      merge(local.describe, { Action = ["ec2:DescribeInstances", "ec2:DescribeInstanceStatus"] }),
      merge(local.stop, { Action = ["ec2:StartInstances", "ec2:StopInstances"] })
    ]
  })
}

output "control" {
  value = {
    instance_id   = var.instance_id
    region        = var.region
    principal_arn = var.config.principal_arn
    role_arn      = aws_iam_role.airflow.arn
    max_minutes   = var.config.max_minutes
    log_group     = aws_cloudwatch_log_group.guard.name
  }
  depends_on = [aws_iam_role_policy.airflow, aws_cloudwatch_event_target.tick]
}
