resource "aws_iam_role" "guard" {
  name = "${local.name}-guard"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_cloudwatch_log_group" "guard" {
  name              = "/aws/lambda/${local.name}-guard"
  retention_in_days = 14
}

resource "aws_iam_role_policy" "guard" {
  name = "check-and-stop"
  role = aws_iam_role.guard.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [local.describe, local.stop, {
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = "${aws_cloudwatch_log_group.guard.arn}:*"
    }]
  })
}

resource "aws_lambda_function" "guard" {
  function_name = "${local.name}-guard"
  role          = aws_iam_role.guard.arn
  runtime       = "python3.13"
  handler       = "watchdog.handler"
  timeout       = 30
  # scripts/power.py builds a deterministic single-source ZIP before plan/apply.
  filename         = "${path.root}/../../.cache/watchdog.zip"
  source_code_hash = filebase64sha256("${path.module}/watchdog.py")
  environment {
    variables = {
      TARGET_ID   = var.instance_id
      MAX_MINUTES = tostring(var.config.max_minutes)
    }
  }
  depends_on = [aws_iam_role_policy.guard]
}

resource "aws_cloudwatch_event_rule" "tick" {
  name                = "${local.name}-guard"
  schedule_expression = "rate(1 minute)"
}

resource "aws_lambda_permission" "tick" {
  statement_id  = "AllowGuardRule"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.guard.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.tick.arn
}

resource "aws_cloudwatch_event_target" "tick" {
  rule       = aws_cloudwatch_event_rule.tick.name
  arn        = aws_lambda_function.guard.arn
  depends_on = [aws_lambda_permission.tick]
}
