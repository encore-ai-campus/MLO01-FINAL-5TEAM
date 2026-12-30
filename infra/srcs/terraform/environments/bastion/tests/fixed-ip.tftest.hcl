mock_provider "aws" {}

run "static_ssh_endpoint" {
  module { source = "../../modules/bastion" }
  command = plan
  variables {
    ami_id        = "ami-0123456789abcdef0"
    instance_type = "t3a.micro"
    key_name      = "fixture"
    name          = "bastion"
    root_gib      = 30
    sg_id         = "sg-bastion"
    subnet_id     = "subnet-public"
    eip           = { allocation_id = "eipalloc-0123456789abcdef0", public_ip = "192.0.2.40" }
  }
  assert {
    condition = (
      !aws_instance.this.associate_public_ip_address &&
      aws_eip_association.ssh.allocation_id == var.eip.allocation_id &&
      !aws_eip_association.ssh.allow_reassociation &&
      output.instance.public_ip == var.eip.public_ip
    )
    error_message = "The jump host must only use its reserved network EIP."
  }
}
