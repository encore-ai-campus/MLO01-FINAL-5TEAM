locals {
  issuer       = "${var.oidc_context.domain}/oidc"
  provider_arn = "arn:aws:iam::${var.account_id}:oidc-provider/${local.issuer}"
  audience     = "sts.amazonaws.com"
  csi          = "ebs-csi-controller"
  spark        = toset(["delta-loader", "spark-decision", "live-decision"])
  supported    = setunion(toset(keys(local.grants)), toset([local.csi]))
  selected     = setintersection(var.identity_services, local.supported)
  accounts = { for k in local.selected : k => {
    namespace                = k == local.csi ? "kube-system" : "default"
    service_account          = k == local.csi ? "ebs-csi-controller-sa" : "team5-${k}"
    executor_service_account = contains(local.spark, k) ? "team5-${k}-executor" : null
  } }
  # Separate Kubernetes RBAC for executors, with the same scoped AWS permissions.
  subjects = merge(
    { for k, sa in local.accounts : k => "system:serviceaccount:${sa.namespace}:${sa.service_account}" },
    { for k, sa in local.accounts : k => [
      "system:serviceaccount:${sa.namespace}:${sa.service_account}",
      "system:serviceaccount:${sa.namespace}:${sa.executor_service_account}"
    ] if sa.executor_service_account != null }
  )
}

resource "aws_iam_openid_connect_provider" "cluster" {
  url            = "https://${local.issuer}"
  client_id_list = [local.audience]
  lifecycle { prevent_destroy = true }
}
output "provider_arn" { value = aws_iam_openid_connect_provider.cluster.arn }

resource "aws_iam_role" "service" {
  lifecycle { prevent_destroy = true }
  for_each = local.accounts
  name     = "mlo430-cloud-${each.key}"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = local.provider_arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = { StringEquals = {
        "${local.issuer}:aud" = local.audience
        "${local.issuer}:sub" = local.subjects[each.key]
      } }
    }]
  })
  depends_on = [aws_iam_openid_connect_provider.cluster]
}

resource "aws_iam_role_policy_attachment" "service" {
  for_each   = local.accounts
  role       = aws_iam_role.service[each.key].name
  policy_arn = each.key == local.csi ? "arn:aws:iam::aws:policy/AmazonEBSCSIDriverPolicyV2" : aws_iam_policy.data[each.key].arn
}

output "binding" {
  value = {
    account_id = var.account_id
    bucket     = var.oidc_context.bucket
    region     = var.region
    issuer     = "https://${local.issuer}"
    scope      = var.identity_scope
  }
}

output "service_accounts" {
  value = { for k, sa in local.accounts : k => merge(sa, {
    role_arn   = aws_iam_role.service[k].arn
    issuer     = "https://${local.issuer}"
    audience   = local.audience
    region     = var.region
    token_file = "/var/run/secrets/aws/token"
  }) }
  depends_on = [aws_iam_role_policy_attachment.service]
}
