mock_provider "aws" {
  mock_data "aws_s3_bucket" { defaults = { bucket_region = "ap-northeast-2", arn = "arn:aws:s3:::mlo430-test-storage" } }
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
    condition     = length(module.nodes.instances) == 11 && length(local.workers) == 4 && output.storage.bucket == null && local.node_port == 30080
    error_message = "Unexpected cloud topology."
  }
}
run "seoul_budget" {
  command = plan
  assert {
    condition = (
      module.nodes.instances["control-plane"].instance_type == "c5a.xlarge" &&
      alltrue([for name in local.workers : module.nodes.instances[name].instance_type == "m5a.xlarge"]) &&
      alltrue([for i in ["01", "02", "03"] : module.nodes.instances["kafka-${i}"].instance_type == "m5a.large"]) &&
      module.nodes.instances["postgresql-01"].instance_type == "r5a.large" &&
      alltrue([for i in ["02", "03"] : module.nodes.instances["postgresql-${i}"].instance_type == "t3.small"]) &&
      alltrue([for name, role in local.roles : var.sizes[role].root_gib == (name == "control-plane" ? 30 : 50)]) &&
      sum([for role in values(local.roles) : var.sizes[role].root_gib]) == 530
    )
    error_message = "Check the upgraded database sizes and 530 GiB private root budget."
  }
}
run "small_deployment" {
  command = plan
  variables { sizes = jsondecode(file("small.json")) }
  assert {
    condition = (
      length(module.nodes.instances) == 11 &&
      alltrue([for name, role in local.roles :
        module.nodes.instances[name].instance_type == (contains(["replicas", "kafka"], role) ? "t3a.small" : "t3a.medium") &&
        var.sizes[role].root_gib == (name == "control-plane" ? 30 : 50)
      ])
    )
    error_message = "Check the small deployment profile and unchanged EC2 root volumes."
  }
}
run "attach_s3" {
  command = plan
  variables { data_bucket = "mlo430-test-storage" }
  assert {
    condition     = output.storage.bucket == "mlo430-test-storage" && length(module.nodes.instances) == 11
    error_message = "S3 integration must not change node count."
  }
}

run "private_node_exporter" {
  command = plan
  override_module {
    target          = module.groups
    override_during = plan
    outputs = {
      ids = {
        controlplane = "sg-controlplane", workers = "sg-workers", primary = "sg-primary",
        replicas     = "sg-replicas", kafka = "sg-kafka", nlb = "sg-nlb"
      }
    }
  }
  assert {
    condition = toset([
      for r in values(module.rules.egress) : "${r.group_id}:${r.peer_id}:${r.protocol}:${r.port}-${r.to_port}"
      if r.port <= 9100 && coalesce(r.to_port, r.port) >= 9100
    ]) == toset([for role in ["controlplane", "workers", "primary", "replicas", "kafka"] : "sg-workers:sg-${role}:tcp:9100-9100"])
    error_message = "Only workers may initiate TCP 9100 connections to the five private node groups."
  }
  assert {
    condition = toset([
      for r in values(module.rules.ingress) : "${r.group_id}:${r.peer_id}:${r.protocol}:${r.port}-${r.to_port}"
      if r.port <= 9100 && coalesce(r.to_port, r.port) >= 9100
    ]) == toset([for role in ["controlplane", "workers", "primary", "replicas", "kafka"] : "sg-${role}:sg-workers:tcp:9100-9100"])
    error_message = "Only the five node groups may accept TCP 9100 from workers, including worker-to-worker traffic."
  }
  assert {
    condition = (
      alltrue([for r in values(module.rules.public_ingress) : r.port > 9100 || coalesce(r.to_port, r.port) < 9100]) &&
      aws_vpc_security_group_ingress_rule.cloudfront.to_port < 9100
    )
    error_message = "Node exporter must never be exposed to public CIDRs or CloudFront."
  }
}
