# Validate the data bucket without granting S3 access to any EC2 node.
data "aws_s3_bucket" "data" {
  count  = var.data_bucket == null ? 0 : 1
  bucket = var.data_bucket
  lifecycle {
    postcondition {
      condition     = self.bucket_region == var.region
      error_message = "Use a same-region data bucket."
    }
  }
}
