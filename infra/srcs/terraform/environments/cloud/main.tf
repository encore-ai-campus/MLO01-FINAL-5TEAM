# docs/images/infra_all_aws.png counts the independent bastion as EC2 number 12.
locals {
  roles = merge(
    { control-plane = "controlplane", postgresql-01 = "primary", postgresql-02 = "replicas", postgresql-03 = "replicas" },
    { for i in range(1, 5) : format("k8s-%02d", i) => "workers" },
    { for i in range(1, 4) : format("kafka-%02d", i) => "kafka" }
  )
  workers   = toset([for name, role in local.roles : name if role == "workers"])
  node_port = 30080
}
module "nodes" {
  source            = "../../modules/compute"
  instance_profiles = local.pgbackrest_profiles
  ami_id            = var.ami_id
  key_name          = var.key_name
  subnet_ids        = var.network.subnet_ids
  sg_ids            = merge(var.network.sg_ids, module.groups.ids)
  extra_sg_ids      = { k8s-01 = [module.nfs_server.ids.nfs] }
  nodes             = { for name, role in local.roles : name => merge(var.sizes[role], { role = role }) }
}
module "nlb" {
  source    = "../../modules/nlb"
  vpc_id    = var.network.vpc_id
  subnet_id = var.network.subnet_ids.private_a
  sg_id     = module.groups.ids.nlb
  workers   = { for name in local.workers : name => module.nodes.instances[name].id }
  port      = local.node_port

  # Gate origin readiness here so the edge module can read the managed cache policy at plan time.
  depends_on = [aws_vpc_security_group_ingress_rule.cloudfront, module.rules]
}
module "edge" {
  source = "../../modules/cloudfront"
  origin = module.nlb.origin
}
output "instances" { value = module.nodes.instances }
output "domain" { value = module.edge.domain }
output "storage" {
  value = { bucket = var.data_bucket, region = var.region }
}
output "target_group_arn" { value = module.nlb.target_group_arn }
