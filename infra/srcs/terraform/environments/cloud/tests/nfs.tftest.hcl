mock_provider "aws" {
  mock_resource "aws_security_group" {
    override_during = plan
    defaults        = { id = "sg-nfs" }
  }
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

run "worker_mounts" {
  command = plan
  assert {
    condition = [
      for r in values(module.rules.egress) : "${r.group_id}:${r.peer_id}:${r.protocol}:${r.port}-${r.to_port}"
      if r.port <= 2049 && coalesce(r.to_port, r.port) >= 2049
    ] == ["sg-workers:sg-nfs:tcp:2049-2049"]
    error_message = "Only workers may initiate NFS connections to the dedicated server group."
  }
  assert {
    condition = [
      for r in values(module.rules.ingress) : "${r.group_id}:${r.peer_id}:${r.protocol}:${r.port}-${r.to_port}"
      if r.port <= 2049 && coalesce(r.to_port, r.port) >= 2049
    ] == ["sg-nfs:sg-workers:tcp:2049-2049"]
    error_message = "Accept TCP 2049 only on the NFS server group from workers."
  }
  assert {
    condition     = alltrue([for r in values(module.rules.public_ingress) : r.port > 2049 || coalesce(r.to_port, r.port) < 2049])
    error_message = "NFS must not be exposed via CIDR rules."
  }
}

run "only_first_worker_serves_nfs" {
  command = plan
  assert {
    condition = (
      length(module.nodes.security_group_ids) == 11 &&
      local.workers == toset(["k8s-01", "k8s-02", "k8s-03", "k8s-04"]) &&
      alltrue([for name, role in local.roles :
        module.nodes.security_group_ids[name] == toset(concat(
          ["sg-private", "sg-${role}"], name == "k8s-01" ? ["sg-nfs"] : []
        ))
      ])
    )
    error_message = "Keep every private and role group and attach the NFS server group only to k8s-01."
  }
}
