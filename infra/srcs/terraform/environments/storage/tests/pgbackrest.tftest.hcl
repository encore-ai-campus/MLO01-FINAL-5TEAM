mock_provider "aws" {}
variables {
  account_id  = "123456789012"
  bucket_name = "fixture-shop-data"
}

run "separate_retained_backup" {
  command = plan
  assert {
    condition = (
      aws_s3_bucket.pgbackrest.bucket == "team5-shop-cloud-pgbackrest" &&
      aws_s3_bucket.pgbackrest.bucket != aws_s3_bucket.this.bucket &&
      !aws_s3_bucket.pgbackrest.force_destroy &&
      output.pgbackrest == { bucket = aws_s3_bucket.pgbackrest.bucket, region = "ap-northeast-2" }
    )
    error_message = "Backups require their own non-purgeable regional bucket."
  }
  assert {
    condition = (
      aws_s3_bucket_public_access_block.pgbackrest.block_public_acls &&
      aws_s3_bucket_public_access_block.pgbackrest.block_public_policy &&
      aws_s3_bucket_public_access_block.pgbackrest.ignore_public_acls &&
      aws_s3_bucket_public_access_block.pgbackrest.restrict_public_buckets &&
      one(aws_s3_bucket_ownership_controls.pgbackrest.rule).object_ownership == "BucketOwnerEnforced" &&
      one(one(aws_s3_bucket_server_side_encryption_configuration.pgbackrest.rule).apply_server_side_encryption_by_default).sse_algorithm == "AES256"
    )
    error_message = "Backup encryption or public access controls missing."
  }
}

run "oidc_never_reads_backups" {
  command = plan
  variables {
    oidc_binding = { bucket = "fixture-shop-data", distribution_arn = "arn:aws:cloudfront::123456789012:distribution/E123ABC" }
  }
  assert {
    condition = (
      one(jsondecode(aws_s3_bucket_policy.pgbackrest.policy).Statement).Effect == "Deny" &&
      one(jsondecode(aws_s3_bucket_policy.pgbackrest.policy).Statement).Condition.Bool["aws:SecureTransport"] == "false" &&
      length(jsondecode(aws_s3_bucket_policy.this.policy).Statement) == 2
    )
    error_message = "Only the application bucket serves public issuer documents."
  }
}

run "reject_same_bucket" {
  command = plan
  variables { bucket_name = "team5-shop-cloud-pgbackrest" }
  expect_failures = [aws_s3_bucket.pgbackrest]
}
