mock_provider "aws" {}
variables {
  account_id   = "123456789012"
  oidc_context = { account_id = "123456789012", region = "ap-northeast-2", bucket = "fixture-shop", domain = "d123.cloudfront.net" }
  identity_scope = {
    run                 = "run-1"
    trial               = "trial-1"
    feedback_run        = "feedback-bronze-1216"
    feedback_checkpoint = "feedback-6ac79500"
    fallback_versions   = ["pop-20191102T000000Z-r1"]
    serving             = { rec_model = [{ trial = "trial-a", version = "v1" }], conversion_model = [{ trial = "trial-b", version = "v2" }] }
  }
  identity_services = ["delta-loader", "spark-decision", "feedback-loader", "redis-rebuild", "day-close", "quality-read", "training-register", "model-promote", "mlflow-artifact", "backend-read", "ebs-csi-controller"]
}
run "least_privilege" {
  command = plan
  assert {
    condition     = length(aws_iam_role.service) == 11 && length(aws_iam_policy.data) == 10 && length(aws_iam_role_policy_attachment.service) == 11 && !contains(keys(aws_iam_policy.data), "ebs-csi-controller")
    error_message = "Check role and policy attachment counts."
  }
  assert {
    condition = alltrue([for k, r in aws_iam_role.service : jsondecode(r.assume_role_policy).Statement == [{
      Effect    = "Allow"
      Action    = "sts:AssumeRoleWithWebIdentity"
      Principal = { Federated = "arn:aws:iam::123456789012:oidc-provider/d123.cloudfront.net/oidc" }
      Condition = { StringEquals = {
        "d123.cloudfront.net/oidc:aud" = "sts.amazonaws.com"
        "d123.cloudfront.net/oidc:sub" = jsondecode(
          contains(["delta-loader", "spark-decision"], k) ?
          jsonencode(["system:serviceaccount:default:team5-${k}", "system:serviceaccount:default:team5-${k}-executor"]) :
          jsonencode(k == "ebs-csi-controller" ? "system:serviceaccount:kube-system:ebs-csi-controller-sa" : "system:serviceaccount:default:team5-${k}")
        )
      } }
    }]])
    error_message = "Only the three Spark roles may trust both their exact driver and executor subjects."
  }
  assert {
    condition = alltrue([for k in var.identity_services :
      output.service_accounts[k].service_account == (k == "ebs-csi-controller" ? "ebs-csi-controller-sa" : "team5-${k}") &&
      output.service_accounts[k].namespace == (k == "ebs-csi-controller" ? "kube-system" : "default") &&
      output.service_accounts[k].executor_service_account == (contains(["delta-loader", "spark-decision"], k) ? "team5-${k}-executor" : null)
    ])
    error_message = "The workload manifest must receive the exact ServiceAccount names trusted by each role."
  }
  assert {
    condition = output.binding == {
      account_id = "123456789012"
      bucket     = "fixture-shop"
      region     = "ap-northeast-2"
      issuer     = "https://d123.cloudfront.net/oidc"
      scope      = var.identity_scope
    }
    error_message = "Identity binding must preserve the normalized scope and the selected account, bucket, region and issuer."
  }
  assert {
    condition     = alltrue([for k, p in aws_iam_policy.data : alltrue([for s in jsondecode(p.policy).Statement : s.Effect != "Allow" || (alltrue([for a in s.Action : startswith(a, "s3:") && !strcontains(a, "*")]) && alltrue([for r in s.Resource : r == "arn:aws:s3:::fixture-shop" || can(regex("^arn:aws:s3:::fixture-shop/(bronze|silver|gold|checkpoints|quality|rec|fallback|day-close|models|trials)/", r))]))])])
    error_message = "Unexpected bucket, unbounded object access or action."
  }
  assert {
    condition     = alltrue([for k in ["backend-read", "quality-read", "redis-rebuild"] : alltrue([for s in jsondecode(aws_iam_policy.data[k].policy).Statement : s.Effect != "Allow" || alltrue([for a in s.Action : contains(["s3:GetObject", "s3:ListBucket", "s3:GetBucketLocation"], a)])])])
    error_message = "Reader can mutate data."
  }
  assert {
    condition     = strcontains(aws_iam_policy.data["backend-read"].policy, "trials/trial-a/rec_model/bundles/v1/manifest.json") && strcontains(aws_iam_policy.data["backend-read"].policy, "trials/trial-b/conversion_model/bundles/v2/purchase.json") && !strcontains(aws_iam_policy.data["backend-read"].policy, "trials/*") && !strcontains(aws_iam_policy.data["spark-decision"].policy, "layered-delta-v1") && strcontains(aws_iam_policy.data["feedback-loader"].policy, "silver/shop_events/feedback-bronze-1216/bronze_feedback/") && !strcontains(aws_iam_policy.data["training-register"].policy, "/operations/")
    error_message = "Unexpected bundle, checkpoint or publication boundary."
  }
}
run "selected_only" {
  command = plan
  variables { identity_services = ["delta-loader"] }
  assert {
    condition     = length(output.service_accounts) == 1 && output.service_accounts["delta-loader"].service_account == "team5-delta-loader" && strcontains(aws_iam_policy.data["delta-loader"].policy, "layered-delta-v1/split/run-1/delta-checkpoint/")
    error_message = "Unexpected services or Delta checkpoint."
  }
}
run "reject_issuer" {
  command = plan
  variables { oidc_context = { account_id = "123456789012", region = "ap-northeast-2", bucket = "fixture-shop", domain = "bad.example.org" } }
  expect_failures = [var.oidc_context]
}
run "reject_wildcard" {
  command = plan
  variables { identity_scope = { run = "*", trial = "trial-1" } }
  expect_failures = [var.identity_scope]
}
run "reject_unknown_sa" {
  command = plan
  variables { identity_services = ["default"] }
  expect_failures = [var.identity_services]
}
run "control_data_and_prefixes" {
  command = plan
  assert {
    condition = alltrue([for k, p in aws_iam_policy.data :
      jsondecode(p.policy).Statement[0].Effect == "Deny" &&
      contains(jsondecode(p.policy).Statement[0].Resource, "arn:aws:s3:::fixture-shop/oidc") &&
      contains(jsondecode(p.policy).Statement[0].Resource, "arn:aws:s3:::fixture-shop/oidc/*") &&
      alltrue([for s in jsondecode(p.policy).Statement :
        (s.Effect != "Allow" || try(s.Condition.StringEquals["s3:ResourceAccount"] == var.account_id, false)) && (!contains(s.Action, "s3:ListBucket") || try(alltrue([for prefix in s.Condition.StringLike["s3:prefix"] : prefix != "" && !startswith(prefix, "*") && !startswith(prefix, "oidc")]), false))
      ])
    ])
    error_message = "Control data must be denied, ListBucket must have scoped prefixes."
  }
  assert {
    condition = (alltrue([for k, p in aws_iam_policy.data : !strcontains(p.policy, "s3:DeleteObject") || contains(["delta-loader", "spark-decision", "feedback-loader", "day-close"], k)]) &&
      strcontains(aws_iam_policy.data["model-promote"].policy, "operations/trial-1/") &&
      !strcontains(aws_iam_policy.data["mlflow-artifact"].policy, "trials/") &&
      strcontains(aws_iam_policy.data["backend-read"].policy, "pop-20191102T000000Z-r1/popular.json.sha256") &&
    aws_iam_role_policy_attachment.service["ebs-csi-controller"].policy_arn == "arn:aws:iam::aws:policy/AmazonEBSCSIDriverPolicyV2")
    error_message = "Check delete scope, promotion, artifact, fallback and CSI boundaries."
  }
}
run "reject_unapproved_backend" {
  command = plan
  variables {
    identity_services = ["backend-read"]
    identity_scope    = { run = "run-1", trial = "trial-1" }
  }
  expect_failures = [aws_iam_policy.data["backend-read"]]
}
run "reject_live_kafka_identity" {
  command = plan
  variables { identity_services = ["live-decision"] }
  expect_failures = [var.identity_services]
}
run "reject_wrong_account" {
  command = plan
  variables { account_id = "999999999999" }
  expect_failures = [var.oidc_context]
}
run "persistent_issuer" {
  command = plan
  assert {
    condition     = aws_iam_openid_connect_provider.cluster.url == "https://d123.cloudfront.net/oidc" && one(aws_iam_openid_connect_provider.cluster.client_id_list) == "sts.amazonaws.com"
    error_message = "Issuer and audience must match the role trust."
  }
}
