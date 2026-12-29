variable "data_bucket" {
  type = string
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$", var.data_bucket))
    error_message = "Use the managed data bucket."
  }
}

locals {
  oidc_keys = ["oidc/.well-known/openid-configuration", "oidc/keys.json"]
  issuer    = "https://${aws_cloudfront_distribution.issuer.domain_name}/oidc"
}

resource "aws_cloudfront_origin_access_control" "oidc" {
  name                              = "mlo430-persistent-issuer"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

resource "aws_cloudfront_cache_policy" "oidc" {
  name        = "mlo430-persistent-issuer"
  min_ttl     = 0
  default_ttl = 60
  max_ttl     = 60
  parameters_in_cache_key_and_forwarded_to_origin {
    enable_accept_encoding_brotli = false
    enable_accept_encoding_gzip   = false
    cookies_config { cookie_behavior = "none" }
    headers_config { header_behavior = "none" }
    query_strings_config { query_string_behavior = "none" }
  }
}

resource "aws_cloudfront_function" "reject" {
  name    = "mlo430-issuer-reject-other-paths"
  runtime = "cloudfront-js-2.0"
  publish = true
  code    = <<-JS
    function handler(event) {
      return {statusCode:404, statusDescription:"Not Found", headers:{"cache-control":{value:"no-store"}}};
    }
  JS
}

resource "aws_cloudfront_distribution" "issuer" {
  enabled = true
  comment = "Persistent Kubernetes OIDC issuer"
  lifecycle { prevent_destroy = true }
  origin {
    origin_id                = "oidc"
    domain_name              = "${var.data_bucket}.s3.${var.region}.amazonaws.com"
    origin_access_control_id = aws_cloudfront_origin_access_control.oidc.id
  }
  default_cache_behavior {
    target_origin_id       = "oidc"
    viewer_protocol_policy = "https-only"
    allowed_methods        = ["GET", "HEAD"]
    cached_methods         = ["GET", "HEAD"]
    cache_policy_id        = aws_cloudfront_cache_policy.oidc.id
    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.reject.arn
    }
  }
  dynamic "ordered_cache_behavior" {
    for_each = local.oidc_keys
    content {
      path_pattern           = "/${ordered_cache_behavior.value}"
      target_origin_id       = "oidc"
      viewer_protocol_policy = "https-only"
      allowed_methods        = ["GET", "HEAD"]
      cached_methods         = ["GET", "HEAD"]
      cache_policy_id        = aws_cloudfront_cache_policy.oidc.id
    }
  }
  restrictions {
    geo_restriction { restriction_type = "none" }
  }
  viewer_certificate { cloudfront_default_certificate = true }
}

output "oidc" {
  value = {
    distribution_id  = aws_cloudfront_distribution.issuer.id
    distribution_arn = aws_cloudfront_distribution.issuer.arn
    account_id       = var.account_id
    region           = var.region
    domain           = aws_cloudfront_distribution.issuer.domain_name
    bucket           = var.data_bucket
    issuer           = local.issuer
    discovery_url    = "${local.issuer}/.well-known/openid-configuration"
    jwks_uri         = "${local.issuer}/keys.json"
    discovery_key    = local.oidc_keys[0]
    jwks_key         = local.oidc_keys[1]
    cache_seconds    = aws_cloudfront_cache_policy.oidc.max_ttl
  }
}
