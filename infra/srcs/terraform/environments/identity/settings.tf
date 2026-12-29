terraform {
  required_version = ">= 1.11, < 2.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.68"
    }
  }
  backend "local" {
    path = "../../states/identity/terraform.tfstate"
  }
}
variable "account_id" { type = string }
variable "region" {
  type    = string
  default = "ap-northeast-2"
}
provider "aws" {
  region              = var.region
  allowed_account_ids = [var.account_id]
  default_tags {
    tags = {
      Project = "mlo430"
      Mode    = "identity"
    }
  }
}
