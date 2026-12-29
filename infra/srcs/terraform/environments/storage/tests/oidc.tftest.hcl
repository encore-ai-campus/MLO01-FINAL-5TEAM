mock_provider "aws" {}
variables {
  account_id  = "123456789012"
  bucket_name = "mlo430-test-storage"
}
run "standalone" {
  command = plan
  assert {
    condition     = length(jsondecode(aws_s3_bucket_policy.this.policy).Statement) == 1 && output.oidc_binding == null
    error_message = "Standalone storage must not grant CloudFront access."
  }
}
run "attach" {
  command = plan
  variables { oidc_binding = { bucket = "mlo430-test-storage", distribution_arn = "arn:aws:cloudfront::123456789012:distribution/E123ABC" } }
  assert {
    condition = (
      length(jsondecode(aws_s3_bucket_policy.this.policy).Statement) == 2 &&
      jsondecode(aws_s3_bucket_policy.this.policy).Statement[0].Sid == "DenyInsecureTransport" &&
      jsondecode(aws_s3_bucket_policy.this.policy).Statement[1] == {
        Sid      = "ReadOIDCPublicDocuments", Effect = "Allow", Principal = { Service = "cloudfront.amazonaws.com" }
        Action   = "s3:GetObject", Condition = { StringEquals = { "AWS:SourceArn" = var.oidc_binding.distribution_arn } }
        Resource = ["arn:aws:s3:::mlo430-test-storage/oidc/.well-known/openid-configuration", "arn:aws:s3:::mlo430-test-storage/oidc/keys.json"]
      } &&
      aws_s3_bucket_public_access_block.this.restrict_public_buckets && output.oidc_binding == var.oidc_binding
    )
    error_message = "OAC must only read the two exact objects for the same account distribution."
  }
}
run "wrong_bucket" {
  command = plan
  variables { oidc_binding = { bucket = "wrong-bucket", distribution_arn = "arn:aws:cloudfront::123456789012:distribution/E123ABC" } }
  expect_failures = [var.oidc_binding]
}
run "wrong_account" {
  command = plan
  variables { oidc_binding = { bucket = "mlo430-test-storage", distribution_arn = "arn:aws:cloudfront::999999999999:distribution/E123ABC" } }
  expect_failures = [var.oidc_binding]
}
run "wildcard" {
  command = plan
  variables { oidc_binding = { bucket = "mlo430-test-storage", distribution_arn = "arn:aws:cloudfront::123456789012:distribution/*" } }
  expect_failures = [var.oidc_binding]
}
