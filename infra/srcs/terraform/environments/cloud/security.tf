module "groups" {
  source = "../../modules/security-groups"
  name   = "mlo430-cloud"
  vpc_id = var.network.vpc_id
  roles  = setunion(toset(values(local.roles)), toset(["nlb"]))
}
# Only the NFS server gets this group. The workers group is shared by all four clients.
module "nfs_server" {
  source = "../../modules/security-groups"
  name   = "mlo430-cloud"
  vpc_id = var.network.vpc_id
  roles  = ["nfs"]
}
data "aws_ec2_managed_prefix_list" "cloudfront" {
  name = "com.amazonaws.global.cloudfront.origin-facing"
}
resource "aws_vpc_security_group_ingress_rule" "cloudfront" {
  security_group_id = module.groups.ids.nlb
  prefix_list_id    = data.aws_ec2_managed_prefix_list.cloudfront.id
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
}
locals {
  k8s = ["controlplane", "workers"]
  db  = ["primary", "replicas"]
  # Directed flows: source group, destination group, port range, protocol.
  flows = concat(
    [["nlb", "workers", local.node_port, local.node_port, "tcp"]],
    [["workers", "nfs", 2049, 2049, "tcp"]],
    # Prometheus runs on workers. The exporter listens on each private EC2 node.
    [for dst in concat(local.k8s, local.db, ["kafka"]) : ["workers", dst, 9100, 9100, "tcp"]],
    [for pair in setproduct(local.k8s, local.k8s) : [pair[0], pair[1], 4789, 4789, "udp"]],
    [for pair in setproduct(local.k8s, local.k8s) : [pair[0], pair[1], 10250, 10250, "tcp"]],
    [for src in local.k8s : [src, "controlplane", 6443, 6443, "tcp"]],
    [for src in local.k8s : [src, "controlplane", 5473, 5473, "tcp"]],
    [for src in local.k8s : [src, "workers", 5473, 5473, "tcp"]],
    [for dst in local.db : ["workers", dst, 5000, 5001, "tcp"]],
    [for dst in local.db : ["workers", dst, 5432, 5432, "tcp"]],
    [["workers", "primary", 6379, 6379, "tcp"], ["workers", "kafka", 9092, 9092, "tcp"], ["kafka", "kafka", 9092, 9093, "tcp"]],
    [for p in setproduct(local.db, local.db, [2379, 2380, 5432, 8008]) : [p[0], p[1], p[2], p[2], "tcp"]]
  )
  sg = merge(module.groups.ids, module.nfs_server.ids)
  links = { for f in local.flows : join("-", f) => {
    source = local.sg[f[0]], destination = local.sg[f[1]], port = tonumber(f[2]), to_port = tonumber(f[3]), protocol = f[4]
  } }
}
module "rules" {
  source  = "../../modules/security-rules"
  ingress = { for k, r in local.links : k => merge(r, { group_id = r.destination, peer_id = r.source }) }
  egress  = { for k, r in local.links : k => merge(r, { group_id = r.source, peer_id = r.destination }) }
  public_egress = { for p in setproduct(toset(values(local.roles)), [80, 443]) : "${p[0]}-${p[1]}" => {
    group_id = local.sg[p[0]], cidr = "0.0.0.0/0", port = p[1]
  } }
}
