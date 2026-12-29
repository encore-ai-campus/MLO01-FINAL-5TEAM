variable "bucket_name" {
  type = string
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$", var.bucket_name))
    error_message = "Use a globally unique, lowercase S3 bucket name (3..63 characters)."
  }
}
resource "aws_s3_bucket" "this" {
  bucket        = var.bucket_name
  force_destroy = false
  lifecycle { prevent_destroy = true }
  tags = { Name = var.bucket_name, Purpose = "spark-data-and-releases" }
}
resource "aws_s3_bucket_public_access_block" "this" {
  bucket                  = aws_s3_bucket.this.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}
resource "aws_s3_bucket_ownership_controls" "this" {
  bucket = aws_s3_bucket.this.id
  rule { object_ownership = "BucketOwnerEnforced" }
}
resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  bucket = aws_s3_bucket.this.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}
resource "aws_s3_bucket_versioning" "this" {
  bucket = aws_s3_bucket.this.id
  versioning_configuration { status = "Enabled" }
}
variable "oidc_binding" {
  type    = object({ bucket = string, distribution_arn = string })
  default = null
  validation {
    condition = var.oidc_binding == null ? true : (
      var.oidc_binding.bucket == var.bucket_name && can(regex("^[0-9]{12}$", var.account_id)) &&
      can(regex("^arn:aws:cloudfront::${var.account_id}:distribution/[A-Z0-9]+$", var.oidc_binding.distribution_arn))
    )
    error_message = "Require the same data bucket and a single CloudFront distribution in this account."
  }
}

locals {
  bucket_arn = "arn:aws:s3:::${var.bucket_name}"
}
output "oidc_binding" { value = var.oidc_binding }
resource "aws_s3_bucket_policy" "this" {
  bucket = aws_s3_bucket.this.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([{
      Sid       = "DenyInsecureTransport", Effect = "Deny", Principal = "*", Action = "s3:*"
      Resource  = [local.bucket_arn, "${local.bucket_arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false", "aws:PrincipalIsAWSService" = "false" } }
      }], var.oidc_binding == null ? [] : [{
      Sid       = "ReadOIDCPublicDocuments"
      Effect    = "Allow"
      Principal = { Service = "cloudfront.amazonaws.com" }
      Action    = "s3:GetObject"
      Resource  = ["${local.bucket_arn}/oidc/.well-known/openid-configuration", "${local.bucket_arn}/oidc/keys.json"]
      Condition = { StringEquals = { "AWS:SourceArn" = var.oidc_binding.distribution_arn } }
    }])
  })
}
output "data_bucket" { value = aws_s3_bucket.this.bucket }
