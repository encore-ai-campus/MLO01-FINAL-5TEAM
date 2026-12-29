mock_provider "aws" {
  mock_data "aws_s3_bucket" {
    defaults = { bucket_region = "ap-northeast-2" }
  }
}

variables {
  account_id = "123456789012"
  ami_id     = "ami-0123456789abcdef0"
  key_name   = "fixture"
  network = {
    account_id     = "123456789012", region = "ap-northeast-2", az = "ap-northeast-2a", vpc_id = "vpc-fixture",
    subnet_ids     = { public_a = "subnet-public", private_a = "subnet-private" },
    route_table_id = "rtb-test", sg_ids = { private = "sg-private", bastion = "sg-bastion" }
  }
  data_bucket = "fixture-shop"
}

run "no_backup_bucket" {
  command = plan
  assert {
    condition = (
      output.pgbackrest == null &&
      length(aws_iam_role.pgbackrest) == 0 &&
      length(aws_iam_role_policy.pgbackrest) == 0 &&
      length(aws_iam_instance_profile.pgbackrest) == 0 &&
      alltrue([for profile in values(module.nodes.instance_profiles) : profile == null])
    )
    error_message = "Cloud without a backup bucket must not give EC2 an instance profile."
  }
}

run "postgres_only" {
  command = plan
  variables { pgbackrest_bucket = "fixture-backups" }
  assert {
    condition = (
      output.pgbackrest.bucket == "fixture-backups" && output.pgbackrest.region == "ap-northeast-2" &&
      length(module.nodes.instance_profiles) == 11 &&
      toset([for name, profile in module.nodes.instance_profiles : name if profile != null]) == toset(["postgresql-01", "postgresql-02", "postgresql-03"]) &&
      alltrue([for profile in values(module.nodes.instance_profiles) : profile == null || profile == one(aws_iam_instance_profile.pgbackrest).name])
    )
    error_message = "The dedicated profile must be attached to the three PostgreSQL hosts only."
  }
  assert {
    condition = (
      one(aws_iam_instance_profile.pgbackrest).role == one(aws_iam_role.pgbackrest).name &&
      one(aws_iam_role_policy.pgbackrest).role == one(aws_iam_role.pgbackrest).name &&
      jsondecode(one(aws_iam_role.pgbackrest).assume_role_policy).Statement == [{
        Effect    = "Allow"
        Principal = { Service = "ec2.amazonaws.com" }
        Action    = "sts:AssumeRole"
      }]
    )
    error_message = "The profile and policy must use the same EC2-only role."
  }
  assert {
    condition = (
      length(jsondecode(one(aws_iam_role_policy.pgbackrest).policy).Statement) == 2 &&
      alltrue([for statement in jsondecode(one(aws_iam_role_policy.pgbackrest).policy).Statement :
        statement.Effect == "Allow" && statement.Condition.StringEquals["s3:ResourceAccount"] == var.account_id
      ]) &&
      one([for statement in jsondecode(one(aws_iam_role_policy.pgbackrest).policy).Statement : toset(statement.Action) if statement.Resource == "arn:aws:s3:::fixture-backups"]) == toset([
        "s3:ListBucket", "s3:GetBucketLocation", "s3:ListBucketMultipartUploads"
      ]) &&
      one([for statement in jsondecode(one(aws_iam_role_policy.pgbackrest).policy).Statement : toset(statement.Action) if statement.Resource == "arn:aws:s3:::fixture-backups/*"]) == toset([
        "s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"
      ])
    )
    error_message = "Grant only backup and multipart operations on the account's backup bucket and its objects."
  }
}

run "reject_application_bucket" {
  command = plan
  variables { pgbackrest_bucket = "fixture-shop" }
  expect_failures = [var.pgbackrest_bucket]
}

run "reject_invalid_bucket" {
  command = plan
  variables { pgbackrest_bucket = "fixture-*" }
  expect_failures = [var.pgbackrest_bucket]
}
