mock_provider "aws" {
  mock_resource "aws_cloudfront_function" {
    defaults = { arn = "arn:aws:cloudfront::123456789012:function/fixture" }
  }
  mock_resource "aws_cloudfront_distribution" {
    defaults = { domain_name = "d123.cloudfront.net", arn = "arn:aws:cloudfront::123456789012:distribution/E123ABC", id = "E123ABC" }
  }
}
variables {
  account_id  = "123456789012"
  region      = "ap-northeast-2"
  data_bucket = "fixture-shop"
}
run "dedicated_issuer" {
  command = apply
  assert {
    condition     = output.oidc.issuer == "https://d123.cloudfront.net/oidc" && output.oidc.jwks_uri == "https://d123.cloudfront.net/oidc/keys.json" && output.oidc.discovery_url == "https://d123.cloudfront.net/oidc/.well-known/openid-configuration" && output.oidc.cache_seconds == 60
    error_message = "Check the #432 contract."
  }
  assert {
    condition     = one(aws_cloudfront_distribution.issuer.origin).domain_name == "fixture-shop.s3.ap-northeast-2.amazonaws.com" && one(aws_cloudfront_distribution.issuer.origin).origin_access_control_id == aws_cloudfront_origin_access_control.oidc.id && aws_cloudfront_origin_access_control.oidc.signing_behavior == "always"
    error_message = "A single signed S3 origin is required."
  }
  assert {
    condition     = length(aws_cloudfront_distribution.issuer.default_cache_behavior[0].function_association) == 1 && join(",", [for b in aws_cloudfront_distribution.issuer.ordered_cache_behavior : b.path_pattern]) == "/oidc/.well-known/openid-configuration,/oidc/keys.json" && alltrue([for b in aws_cloudfront_distribution.issuer.ordered_cache_behavior : b.viewer_protocol_policy == "https-only" && toset(b.allowed_methods) == toset(["GET", "HEAD"])])
    error_message = "Allow exactly two public paths over HTTPS."
  }
}
