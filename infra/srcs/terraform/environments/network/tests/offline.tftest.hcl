mock_provider "aws" {

}
variables {
  account_id = "123456789012"
  vpc_cidr   = "10.250.0.0/16"
}
run "existing_eip_stays_outside_state_ownership" {
  command = plan
  variables { bastion_eip_allocation_id = "eipalloc-0123456789abcdef0" }
  assert {
    condition     = length(aws_eip.bastion) == 0 && length(data.aws_eip.existing) == 1 && output.network.bastion_eip.allocation_id == var.bastion_eip_allocation_id
    error_message = "Do not allocate or manage a replacement for an operator-owned EIP."
  }
}
run "reject_ip_literal" {
  command = plan
  variables { bastion_eip_allocation_id = "192.0.2.11" }
  expect_failures = [var.bastion_eip_allocation_id]
}
run "topology" {
  command = plan
  assert {
    condition     = aws_eip.bastion[0].domain == "vpc" && aws_eip.bastion[0].tags.Role == "bastion"
    error_message = "The network must own the fixed SSH address independently from NAT."
  }
  assert {
    condition     = length(module.network.nat_gateway_ids) == 1 && length(module.network.subnet_ids) == 2 && length(module.network.route_table_ids) == 2
    error_message = "Unexpected network topology."
  }
  assert {
    condition     = aws_vpc_endpoint.s3.service_name == "com.amazonaws.ap-northeast-2.s3" && aws_vpc_endpoint.s3.vpc_endpoint_type == "Gateway"
    error_message = "Keep the regional S3 Gateway endpoint on the private route table."
  }
}
