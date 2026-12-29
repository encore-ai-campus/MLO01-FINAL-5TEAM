variable "vpc_id" { type = string }
variable "subnet_id" { type = string }
variable "sg_id" { type = string }
variable "workers" { type = map(string) }
variable "port" { type = number }
resource "aws_lb" "frontend" {
  name                             = "mlo430-cloud"
  internal                         = true
  load_balancer_type               = "network"
  subnets                          = [var.subnet_id]
  security_groups                  = [var.sg_id]
  enable_cross_zone_load_balancing = false
}
resource "aws_lb_target_group" "frontend" {
  name_prefix          = "front-"
  vpc_id               = var.vpc_id
  port                 = var.port
  protocol             = "TCP"
  target_type          = "instance"
  preserve_client_ip   = false
  deregistration_delay = 30
  health_check {
    protocol            = "HTTP"
    path                = "/static/storefront.css"
    port                = "traffic-port"
    matcher             = "200"
    interval            = 10
    healthy_threshold   = 2
    unhealthy_threshold = 2
  }
  lifecycle { create_before_destroy = true }
}
resource "aws_lb_target_group_attachment" "workers" {
  for_each         = var.workers
  target_group_arn = aws_lb_target_group.frontend.arn
  target_id        = each.value
}
resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.frontend.arn
  port              = 80
  protocol          = "TCP"
  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.frontend.arn
  }
}
output "origin" {
  value      = { arn = aws_lb.frontend.arn, dns = aws_lb.frontend.dns_name }
  depends_on = [aws_lb_listener.http, aws_lb_target_group_attachment.workers]
}
output "target_group_arn" { value = aws_lb_target_group.frontend.arn }
