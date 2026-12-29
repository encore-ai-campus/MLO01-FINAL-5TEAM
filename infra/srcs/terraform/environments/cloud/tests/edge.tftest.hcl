mock_provider "aws" {}
run "private_nlb" {
  command = plan
  module { source = "../../modules/nlb" }
  variables {
    vpc_id    = "vpc-fixture"
    sg_id     = "sg-fixture"
    subnet_id = "subnet-fixture"
    port      = 30080
    workers   = { for i in range(4) : "worker-${i}" => "i-0000000000000000${i}" }
  }
  assert {
    condition     = aws_lb.frontend.internal && aws_lb.frontend.load_balancer_type == "network" && length(aws_lb.frontend.subnets) == 1 && length(aws_lb_target_group_attachment.workers) == 4
    error_message = "Expected one private subnet and four workers."
  }
  assert {
    condition     = aws_lb_listener.http.protocol == "TCP" && aws_lb_listener.http.port == 80 && aws_lb_target_group.frontend.port == 30080 && aws_lb_target_group.frontend.health_check[0].path == "/static/storefront.css"
    error_message = "The NLB must forward HTTP to the frontend NodePort."
  }
}
run "cloudfront_https" {
  command = plan
  module { source = "../../modules/cloudfront" }
  variables {
    origin = { arn = "arn:aws:elasticloadbalancing:ap-northeast-2:123456789012:loadbalancer/net/fixture/0123456789abcdef", dns = "fixture.example.org" }
  }
  assert {
    condition     = aws_cloudfront_vpc_origin.shop.vpc_origin_endpoint_config[0].origin_protocol_policy == "http-only" && aws_cloudfront_distribution.shop.default_cache_behavior[0].viewer_protocol_policy == "redirect-to-https" && aws_cloudfront_distribution.shop.ordered_cache_behavior[0].viewer_protocol_policy == "redirect-to-https"
    error_message = "Viewer HTTPS and private HTTP must remain separate."
  }
  assert {
    condition     = aws_cloudfront_response_headers_policy.security.security_headers_config[0].strict_transport_security[0].override && aws_cloudfront_distribution.shop.ordered_cache_behavior[0].path_pattern == "/static/*" && data.aws_cloudfront_cache_policy.disabled.name == "Managed-CachingDisabled"
    error_message = "Missing HSTS or incorrect cache policy."
  }
}
