variable "network" {
  description = "Injected by infra.sh from the network state."
  type = object({
    bastion_eip    = optional(object({ allocation_id = string, public_ip = string }))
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
variable "admin_cidr" {
  type = string
  validation {
    condition     = can(cidrnetmask(var.admin_cidr)) && endswith(var.admin_cidr, "/32")
    error_message = "Provide the administrator's IPv4 address with /32."
  }
}
module "access" {
  source         = "../../modules/security-rules"
  public_ingress = { admin = { group_id = var.network.sg_ids.bastion, cidr = var.admin_cidr, port = 22 } }
}
module "bastion" {
  source        = "../../modules/bastion"
  eip           = var.network.bastion_eip
  name          = "bastion"
  ami_id        = var.ami_id
  key_name      = var.key_name
  subnet_id     = var.network.subnet_ids.public_a
  sg_id         = var.network.sg_ids.bastion
  instance_type = "t3a.micro"
  root_gib      = 30
}
output "bastion" { value = module.bastion.instance }
