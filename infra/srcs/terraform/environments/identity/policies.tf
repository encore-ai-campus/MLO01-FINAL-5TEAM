locals {
  bucket          = "arn:aws:s3:::${var.oidc_context.bucket}"
  owner           = { "s3:ResourceAccount" = var.account_id }
  selected_grants = { for k, g in local.grants : k => g if contains(local.selected, k) }
  scopes = { for k, g in local.selected_grants : k => {
    list      = concat(try(g.source, []), try(g.dirs, []), try(g.temp, []))
    read      = distinct(concat(try(g.read, []), try(g.update, []), [for p in concat(try(g.source, []), try(g.dirs, []), try(g.temp, [])) : "${p}/*"]))
    write     = concat(try(g.update, []), [for p in concat(try(g.dirs, []), try(g.temp, [])) : "${p}/*"])
    multipart = [for p in concat(try(g.dirs, []), try(g.temp, [])) : "${p}/*"]
    delete    = [for p in try(g.temp, []) : "${p}/*"]
  } }
  actions = {
    read      = ["s3:GetObject"]
    write     = ["s3:PutObject"]
    multipart = ["s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"]
    delete    = ["s3:DeleteObject"]
  }
  documents = { for k, g in local.scopes : k => jsonencode({
    Version = "2012-10-17"
    Statement = concat(
      [{ Sid = "ProtectControlData", Effect = "Deny", Action = ["s3:*"], Resource = ["${local.bucket}/oidc", "${local.bucket}/oidc/*"] }],
      length(g.list) > 0 ? [
        { Sid = "ListOwnPrefixes", Effect = "Allow", Action = ["s3:ListBucket"], Resource = [local.bucket],
        Condition = { StringEquals = local.owner, StringLike = { "s3:prefix" = flatten([for p in g.list : [p, "${p}/*"]]) } } }
      ] : [],
      length(g.list) > 0 ? [{ Sid = "BucketRegion", Effect = "Allow", Action = ["s3:GetBucketLocation"], Resource = [local.bucket], Condition = { StringEquals = local.owner } }] : [],
      [for operation, actions in local.actions : {
        Effect    = "Allow"
        Action    = actions
        Condition = { StringEquals = local.owner }
        Resource  = [for path in g[operation] : "${local.bucket}/${path}"]
      } if length(g[operation]) > 0]
    )
  }) }
}

resource "aws_iam_policy" "data" {
  for_each = local.documents
  name     = "mlo430-cloud-${each.key}"
  policy   = each.value
  lifecycle {
    precondition {
      condition     = length(local.scopes[each.key].read) > 0 && length(each.value) <= 6144
      error_message = "Select approved bundles or popularity versions for readers and keep the managed policy within 6144 characters."
    }
  }
}
