mock_provider "aws" {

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
  admin_cidr = "192.0.2.1/32"
}
run "topology" {
  assert {
    condition     = output.bastion.instance_type == "t3a.micro"
    error_message = "Expected a t3a.micro bastion."
  }
  command = plan
  assert {
    condition     = module.access.public_ingress.admin.port == 22 && length(module.access.public_ingress) == 1
    error_message = "Unexpected bastion topology."
  }
}
run "reject_open_ssh" {
  command = plan
  variables { admin_cidr = "0.0.0.0/0" }
  expect_failures = [var.admin_cidr]
}
