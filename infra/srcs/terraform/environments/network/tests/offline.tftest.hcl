mock_provider "aws" {

}
variables {
  account_id = "123456789012"
  vpc_cidr   = "10.250.0.0/16"
}
run "topology" {
  command = plan
  assert {
    condition     = length(module.network.nat_gateway_ids) == 1 && length(module.network.subnet_ids) == 2 && length(module.network.route_table_ids) == 2
    error_message = "Unexpected network topology."
  }
  assert {
    condition     = aws_vpc_endpoint.s3.service_name == "com.amazonaws.ap-northeast-2.s3" && aws_vpc_endpoint.s3.vpc_endpoint_type == "Gateway"
    error_message = "Keep the regional S3 Gateway endpoint on the private route table."
  }
}
