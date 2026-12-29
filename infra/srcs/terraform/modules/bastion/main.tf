variable "name" { type = string }

variable "ami_id" {
  type = string
  validation {
    condition     = can(regex("^ami-[0-9a-f]+$", var.ami_id))
    error_message = "확인한 Ubuntu x86_64 AMI ID를 설정하세요."
  }
}
variable "instance_type" { type = string }
variable "root_gib" { type = number }
variable "subnet_id" { type = string }
variable "sg_id" { type = string }
variable "key_name" { type = string }
resource "aws_instance" "this" {
  ami                         = var.ami_id
  instance_type               = var.instance_type
  subnet_id                   = var.subnet_id
  vpc_security_group_ids      = [var.sg_id]
  key_name                    = var.key_name
  associate_public_ip_address = true
  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.root_gib
    encrypted             = true
    delete_on_termination = false
  }
  metadata_options {
    http_endpoint = "enabled"
    http_tokens   = "required"
  }
  credit_specification { cpu_credits = "standard" }
  tags = { Name = var.name, Role = "bastion" }
}
output "instance" {
  value = { id = aws_instance.this.id, instance_type = aws_instance.this.instance_type, public_ip = aws_instance.this.public_ip }
}
