# The Cloud trial can be destroyed and recreated without deleting the repository.
locals {
  pgbackrest_bucket = jsondecode(file("${path.module}/pgbackrest.json")).bucket
  pgbackrest_arn    = "arn:aws:s3:::${local.pgbackrest_bucket}"
}

resource "aws_s3_bucket" "pgbackrest" {
  bucket        = local.pgbackrest_bucket
  force_destroy = false
  tags          = { Name = local.pgbackrest_bucket, Purpose = "postgresql-pgbackrest" }

  lifecycle {
    prevent_destroy = true
    precondition {
      condition     = local.pgbackrest_bucket != var.bucket_name
      error_message = "Use separate application and pgBackRest buckets."
    }
  }
}

resource "aws_s3_bucket_ownership_controls" "pgbackrest" {
  bucket = aws_s3_bucket.pgbackrest.id
  rule { object_ownership = "BucketOwnerEnforced" }
}

resource "aws_s3_bucket_public_access_block" "pgbackrest" {
  bucket                  = aws_s3_bucket.pgbackrest.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "pgbackrest" {
  bucket = aws_s3_bucket.pgbackrest.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}

resource "aws_s3_bucket_policy" "pgbackrest" {
  bucket = aws_s3_bucket.pgbackrest.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [local.pgbackrest_arn, "${local.pgbackrest_arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false", "aws:PrincipalIsAWSService" = "false" } }
    }]
  })
}

# pgBackRest manages expiration. No S3 versioning or independent object expiry.
output "pgbackrest" {
  value = { bucket = aws_s3_bucket.pgbackrest.bucket, region = var.region }
  depends_on = [
    aws_s3_bucket_ownership_controls.pgbackrest,
    aws_s3_bucket_public_access_block.pgbackrest,
    aws_s3_bucket_server_side_encryption_configuration.pgbackrest,
    aws_s3_bucket_policy.pgbackrest,
  ]
}
