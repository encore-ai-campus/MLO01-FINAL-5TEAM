mock_provider "aws" {}
run "shop_only" {
  command = plan
  module { source = "../../modules/cloudfront" }
  variables {
    origin = { arn = "arn:aws:elasticloadbalancing:ap-northeast-2:123456789012:loadbalancer/net/fixture/0123456789abcdef", dns = "fixture.example.org" }
  }
  assert {
    condition     = length(aws_cloudfront_distribution.shop.origin) == 1 && length(aws_cloudfront_distribution.shop.ordered_cache_behavior) == 1 && aws_cloudfront_distribution.shop.ordered_cache_behavior[0].path_pattern == "/static/*"
    error_message = "Shop must not serve issuer documents."
  }
}
