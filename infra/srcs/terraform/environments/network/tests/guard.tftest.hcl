mock_provider "aws" {}
run "reject_public_cidr" {
  command = plan
  variables {
    account_id = "123456789012"
    vpc_cidr   = "192.0.2.0/24"
  }
  expect_failures = [var.vpc_cidr]
}
run "reject_kubernetes_overlap" {
  command = plan
  variables {
    account_id = "123456789012"
    vpc_cidr   = "10.100.0.0/16"
  }
  expect_failures = [var.vpc_cidr]
}
