data "archive_file" "lambda" {
  type        = "zip"
  source_dir  = "${path.module}/../lambda"
  excludes    = ["test_app.py", "test_discord.py", "__pycache__", "*.pyc"] # ship the modules, not the tests
  output_path = "${path.module}/build/lambda.zip"
}

# ---- secret slots, one set per connector. Terraform creates them with a placeholder;
# you paste the real values once (README step 4). Terraform never sees the real values.
# To add a connector, add its entries here and an import + CONNECTORS line in lambda/app.py.
locals {
  secret_params = {
    "github/token"          = "Fine-grained GitHub token (Contents: read/write on the allowed repos only)"
    "github/shared-secret"  = "Secret Claude sends in the x-api-key header for the /github connector"
    "discord/bot-token"     = "Discord bot token (bot needs View Channels, Send Messages, Read Message History, Manage Messages)"
    "discord/shared-secret" = "Secret Claude sends in the x-api-key header for the /discord connector"
  }
}

resource "aws_ssm_parameter" "secret" {
  for_each    = local.secret_params
  name        = "/${var.name}/${each.key}"
  description = each.value
  type        = "SecureString"
  value       = "REPLACE_ME"
  lifecycle { ignore_changes = [value] }
}

# ---- IAM
data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda" {
  name               = var.name
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

resource "aws_iam_role_policy_attachment" "logs" {
  role       = aws_iam_role.lambda.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "ssm_read" {
  statement {
    actions   = ["ssm:GetParameter"]
    resources = [for p in aws_ssm_parameter.secret : p.arn]
  }
  # SecureStrings use the AWS-managed key alias/aws/ssm; if you switch to a customer-managed key, add kms:Decrypt here.
}

resource "aws_iam_role_policy" "ssm_read" {
  name   = "read-own-secrets"
  role   = aws_iam_role.lambda.id
  policy = data.aws_iam_policy_document.ssm_read.json
}

# ---- function
resource "aws_cloudwatch_log_group" "lambda" {
  name              = "/aws/lambda/${var.name}"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "this" {
  function_name    = var.name
  role             = aws_iam_role.lambda.arn
  runtime          = "python3.13"
  handler          = "app.handler"
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  timeout          = 20
  memory_size      = 128

  environment {
    variables = {
      # GitHub connector
      ALLOWED_REPOS              = join(",", var.allowed_repos)
      WRITE_BRANCH               = var.write_branch
      WRITE_PATH_PREFIXES        = join(",", var.write_path_prefixes)
      GITHUB_TOKEN_PARAM         = aws_ssm_parameter.secret["github/token"].name
      GITHUB_SHARED_SECRET_PARAM = aws_ssm_parameter.secret["github/shared-secret"].name
      # Discord connector
      DISCORD_BOT_TOKEN_PARAM     = aws_ssm_parameter.secret["discord/bot-token"].name
      DISCORD_SHARED_SECRET_PARAM = aws_ssm_parameter.secret["discord/shared-secret"].name
    }
  }

  depends_on = [aws_cloudwatch_log_group.lambda, aws_iam_role_policy_attachment.logs]
}

# ---- public front door: API Gateway REST API with an IP allowlist (Claude's outbound range).
# Every connector path (/github, /discord, ...) is proxied to the same Lambda; each connector
# still checks its own shared secret inside the function. The allowlist is a second layer.
resource "aws_api_gateway_rest_api" "this" {
  name                         = var.name
  disable_execute_api_endpoint = false
  endpoint_configuration { types = ["REGIONAL"] }
}

resource "aws_api_gateway_rest_api_policy" "allowlist" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect    = "Allow"
        Principal = "*"
        Action    = "execute-api:Invoke"
        Resource  = "${aws_api_gateway_rest_api.this.execution_arn}/*"
      },
      {
        Effect    = "Deny"
        Principal = "*"
        Action    = "execute-api:Invoke"
        Resource  = "${aws_api_gateway_rest_api.this.execution_arn}/*"
        Condition = { NotIpAddress = { "aws:SourceIp" = var.allowed_cidrs } }
      },
    ]
  })
}

resource "aws_api_gateway_resource" "proxy" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_rest_api.this.root_resource_id
  path_part   = "{proxy+}"
}

resource "aws_api_gateway_method" "proxy" {
  rest_api_id   = aws_api_gateway_rest_api.this.id
  resource_id   = aws_api_gateway_resource.proxy.id
  http_method   = "ANY"
  authorization = "NONE" # each connector's shared secret is checked in the Lambda
}

resource "aws_api_gateway_integration" "proxy" {
  rest_api_id             = aws_api_gateway_rest_api.this.id
  resource_id             = aws_api_gateway_resource.proxy.id
  http_method             = aws_api_gateway_method.proxy.http_method
  type                    = "AWS_PROXY"
  integration_http_method = "POST"
  uri                     = aws_lambda_function.this.invoke_arn
}

resource "aws_lambda_permission" "apigw" {
  statement_id  = "AllowApiGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.this.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_api_gateway_rest_api.this.execution_arn}/*/*"
}

resource "aws_api_gateway_deployment" "this" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  triggers = {
    redeploy = sha1(jsonencode([
      aws_api_gateway_resource.proxy.id,
      aws_api_gateway_method.proxy.id,
      aws_api_gateway_integration.proxy.id,
      aws_api_gateway_rest_api_policy.allowlist.policy,
    ]))
  }
  lifecycle { create_before_destroy = true }
}

resource "aws_api_gateway_stage" "prod" {
  rest_api_id   = aws_api_gateway_rest_api.this.id
  deployment_id = aws_api_gateway_deployment.this.id
  stage_name    = "prod"
}

resource "aws_api_gateway_method_settings" "all" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  stage_name  = aws_api_gateway_stage.prod.stage_name
  method_path = "*/*"
  settings {
    throttling_rate_limit  = 5
    throttling_burst_limit = 10
  }
}
