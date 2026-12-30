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
}
run "topology" {
  command = plan
  assert {
    condition     = length(module.nodes.instances) == 1 && !output.onprem_route_configured && length(module.power) == 0
    error_message = "Unexpected hybrid topology."
  }
}
run "training_power" {
  command = plan
  variables {
    hybrid_power = { principal_arn = "arn:aws:iam::123456789012:role/airflow", max_minutes = 90 }
  }
  assert {
    condition     = length(module.power) == 1 && output.power_control.max_minutes == 90
    error_message = "Hybrid training must have its own guard."
  }
}
run "attach_onprem" {
  command = plan
  variables { onprem = { cidr = "192.0.2.0/24", transit_gateway_id = "tgw-abcdef01", ports = [5000, 9000] } }
  assert {
    condition     = output.onprem_route_configured && length(aws_route.onprem) == 1
    error_message = "Missing on-premises route."
  }
}
