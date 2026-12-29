variable "network" {
  description = "Injected by infra.sh from the network state."
  type = object({
    account_id     = string
    region         = string
    vpc_id         = string
    subnet_ids     = map(string)
    sg_ids         = map(string)
    route_table_id = string
    az             = string
  })
  validation {
    condition     = var.network.account_id == var.account_id && var.network.region == var.region && can(regex("^vpc-", var.network.vpc_id))
    error_message = "Network state does not match the selected account and region."
  }
}
variable "ami_id" { type = string }
variable "key_name" { type = string }
variable "onprem" {
  description = "Existing transit gateway attached to this VPC, with return routing already in place."
  type        = object({ cidr = string, transit_gateway_id = string, ports = set(number) })
  default     = null
  validation {
    condition     = var.onprem == null ? true : can(cidrnetmask(var.onprem.cidr)) && !endswith(var.onprem.cidr, "/0") && can(regex("^tgw-[0-9a-f]+$", var.onprem.transit_gateway_id)) && length(var.onprem.ports) > 0
    error_message = "Specify a private destination, transit gateway and storage/MLflow ports."
  }
}
resource "aws_route" "onprem" {
  count                  = var.onprem == null ? 0 : 1
  route_table_id         = var.network.route_table_id
  destination_cidr_block = var.onprem.cidr
  transit_gateway_id     = var.onprem.transit_gateway_id
}
module "groups" {
  source = "../../modules/security-groups"
  name   = "mlo430-hybrid"
  vpc_id = var.network.vpc_id
  roles  = ["training"]
}
module "rules" {
  source = "../../modules/security-rules"
  public_egress = merge(
    { for p in [80, 443] : "packages-${p}" => { group_id = module.groups.ids.training, cidr = "0.0.0.0/0", port = p } },
    var.onprem == null ? {} : { for p in var.onprem.ports : "onprem-${p}" => { group_id = module.groups.ids.training, cidr = var.onprem.cidr, port = p } }
  )
}
module "nodes" {
  source     = "../../modules/compute"
  name       = "mlo430-hybrid"
  ami_id     = var.ami_id
  key_name   = var.key_name
  subnet_ids = var.network.subnet_ids
  sg_ids     = merge(var.network.sg_ids, module.groups.ids)
  nodes      = { training = { role = "training", instance_type = "m5a.xlarge", root_gib = 30 } }
}
output "instances" { value = module.nodes.instances }
output "onprem_route_configured" { value = var.onprem != null }
