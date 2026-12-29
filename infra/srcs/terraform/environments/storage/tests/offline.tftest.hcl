mock_provider "aws" {

}
variables {
  account_id  = "123456789012"
  bucket_name = "mlo430-test-storage"
}
run "topology" {
  command = plan
  assert {
    condition     = !aws_s3_bucket.this.force_destroy && aws_s3_bucket_public_access_block.this.block_public_policy && aws_s3_bucket_versioning.this.versioning_configuration[0].status == "Enabled"
    error_message = "Unexpected storage topology."
  }
}
