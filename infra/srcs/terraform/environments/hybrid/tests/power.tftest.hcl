mock_provider "aws" {}

variables {
  account_id  = "123456789012"
  instance_id = "i-0123456789abcdef0"
  region      = "ap-northeast-2"
  target      = "training"
  config = {
    principal_arn = "arn:aws:iam::123456789012:role/airflow"
    max_minutes   = 90
  }
}
run "power_policy" {
  module { source = "../../modules/power" }
  command = plan
  assert {
    condition = (
      jsondecode(aws_iam_role.airflow.assume_role_policy).Statement[0].Principal.AWS == var.config.principal_arn &&
      jsondecode(aws_iam_role_policy.airflow.policy).Statement[1].Resource == "arn:aws:ec2:ap-northeast-2:123456789012:instance/i-0123456789abcdef0" &&
      jsondecode(aws_iam_role_policy.airflow.policy).Statement[1].Action == ["ec2:StartInstances", "ec2:StopInstances"] &&
      jsondecode(aws_iam_role_policy.airflow.policy).Statement[0].Condition.StringEquals["aws:RequestedRegion"] == var.region
    )
    error_message = "Unexpected grant or trust boundary."
  }
  assert {
    condition = (
      local.stop.Action == ["ec2:StopInstances"] &&
      local.stop.Condition.StringEquals["ec2:ResourceTag/Mode"] == "hybrid" &&
      aws_cloudwatch_event_rule.tick.schedule_expression == "rate(1 minute)" &&
      aws_lambda_function.guard.environment[0].variables.TARGET_ID == var.instance_id &&
      aws_lambda_function.guard.environment[0].variables.MAX_MINUTES == "90"
    )
    error_message = "Watchdog target, cadence or privileges changed."
  }
}
run "disallow_foreign_identity" {
  module { source = "../../modules/power" }
  command = plan
  variables { config = { principal_arn = "arn:aws:iam::111111111111:role/airflow", max_minutes = 10 } }
  expect_failures = [var.config]
}
run "disallow_unbounded" {
  module { source = "../../modules/power" }
  command = plan
  variables { config = { principal_arn = "arn:aws:iam::123456789012:user/airflow", max_minutes = 0 } }
  expect_failures = [var.config]
}
