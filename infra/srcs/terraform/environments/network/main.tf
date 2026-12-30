variable "vpc_cidr" {
  type = string
  validation {
    condition     = can(cidrnetmask(var.vpc_cidr)) && endswith(var.vpc_cidr, "/16") && can(regex("^(10\\.|172\\.(1[6-9]|2[0-9]|3[01])\\.|192\\.168\\.)", var.vpc_cidr)) && try(cidrhost(var.vpc_cidr, 0) == split("/", var.vpc_cidr)[0], false) && !can(regex("^10[.](244|9[6-9]|10[0-9]|11[01])[.]", var.vpc_cidr))
    error_message = "Choose a non-overlapping private IPv4 /16 network."
  }
}
variable "az" {
  type    = string
  default = "ap-northeast-2a"
}
data "aws_availability_zone" "single" { name = var.az }
module "network" {
  source         = "../../modules/network"
  name           = "mlo430"
  cidr           = var.vpc_cidr
  az_ids         = { a = data.aws_availability_zone.single.zone_id }
  public_subnets = true
  egress         = "nat"
}
module "groups" {
  source = "../../modules/security-groups"
  name   = "mlo430"
  vpc_id = module.network.vpc_id
  roles  = ["bastion", "private"]
}
module "access" {
  source  = "../../modules/security-rules"
  ingress = { ssh = { group_id = module.groups.ids.private, peer_id = module.groups.ids.bastion, port = 22 } }
  egress  = { ssh = { group_id = module.groups.ids.bastion, peer_id = module.groups.ids.private, port = 22 } }
}
# Keep same-region S3 transfers off the NAT.
resource "aws_vpc_endpoint" "s3" {
  vpc_endpoint_type = "Gateway"
  vpc_id            = module.network.vpc_id
  service_name      = "com.amazonaws.${var.region}.s3"
  route_table_ids   = [module.network.route_table_ids.private_a]
}
variable "bastion_eip_allocation_id" {
  description = "Existing operator-owned Seoul Elastic IP. Never release this allocation on network teardown."
  type        = string
  default     = null
  validation {
    condition     = var.bastion_eip_allocation_id == null || can(regex("^eipalloc-([0-9a-f]{8}|[0-9a-f]{17})$", var.bastion_eip_allocation_id))
    error_message = "Supply an Elastic IP allocation ID (eipalloc-...), not the IPv4 address."
  }
}

data "aws_eip" "existing" {
  count = var.bastion_eip_allocation_id == null ? 0 : 1
  id    = var.bastion_eip_allocation_id
}

# Keep the SSH endpoint through a standalone bastion replacement.
resource "aws_eip" "bastion" {
  count  = var.bastion_eip_allocation_id == null ? 1 : 0
  domain = "vpc"
  tags   = { Name = "mlo430-bastion", Role = "bastion" }
}

output "network" {
  value = {
    bastion_eip = var.bastion_eip_allocation_id == null ? {
      allocation_id = aws_eip.bastion[0].id
      public_ip     = aws_eip.bastion[0].public_ip
      } : {
      allocation_id = var.bastion_eip_allocation_id
      public_ip     = data.aws_eip.existing[0].public_ip
    }
    account_id     = var.account_id
    region         = var.region
    az             = var.az
    vpc_id         = module.network.vpc_id
    subnet_ids     = module.network.subnet_ids
    sg_ids         = module.groups.ids
    route_table_id = module.network.route_table_ids.private_a
  }
  depends_on = [module.access, aws_vpc_endpoint.s3]
}
