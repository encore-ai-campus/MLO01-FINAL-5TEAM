variable "pgbackrest_bucket" {
  type        = string
  default     = null
  description = "Dedicated pgBackRest bucket managed outside the Cloud trial."
  validation {
    condition = var.pgbackrest_bucket == null ? true : (
      can(regex("^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$", var.pgbackrest_bucket)) &&
      var.pgbackrest_bucket != var.data_bucket
    )
    error_message = "Use a dedicated backup bucket name distinct from the application bucket."
  }
}

locals {
  pgbackrest_enabled    = var.pgbackrest_bucket != null
  pgbackrest_bucket_arn = local.pgbackrest_enabled ? "arn:aws:s3:::${var.pgbackrest_bucket}" : null
  pgbackrest_profiles = local.pgbackrest_enabled ? {
    for name, role in local.roles : name => aws_iam_instance_profile.pgbackrest[0].name
    if contains(["primary", "replicas"], role)
  } : {}
}

# Every PostgreSQL host can become primary after a failover.
resource "aws_iam_role" "pgbackrest" {
  count = local.pgbackrest_enabled ? 1 : 0
  name  = "mlo430-cloud-pgbackrest"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "pgbackrest" {
  count = local.pgbackrest_enabled ? 1 : 0
  name  = "pgbackrest-repository"
  role  = aws_iam_role.pgbackrest[0].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect    = "Allow"
        Action    = ["s3:ListBucket", "s3:GetBucketLocation", "s3:ListBucketMultipartUploads"]
        Resource  = local.pgbackrest_bucket_arn
        Condition = { StringEquals = { "s3:ResourceAccount" = var.account_id } }
      },
      {
        Effect    = "Allow"
        Action    = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"]
        Resource  = "${local.pgbackrest_bucket_arn}/*"
        Condition = { StringEquals = { "s3:ResourceAccount" = var.account_id } }
      }
    ]
  })
}

resource "aws_iam_instance_profile" "pgbackrest" {
  count      = local.pgbackrest_enabled ? 1 : 0
  name       = "mlo430-cloud-pgbackrest"
  role       = aws_iam_role.pgbackrest[0].name
  depends_on = [aws_iam_role_policy.pgbackrest]
}

output "pgbackrest" {
  value = local.pgbackrest_enabled ? { bucket = var.pgbackrest_bucket, region = var.region } : null
}
