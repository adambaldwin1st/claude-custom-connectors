data "archive_file" "lambda" {
  type        = "zip"
  source_dir  = "${path.module}/../lambda"
  excludes    = ["test_app.py", "__pycache__", "*.pyc"] # ship the modules, not the tests
  output_path = "${path.module}/build/lambda.zip"
}

# ---- secret slots, one set per connector. Terraform creates them with a placeholder;
# you paste the real values once (README step 4). Terraform never sees the real values.
# To add a connector, add its entries here and an import + CONNECTORS line in lambda/app.py.
locals {
  secret_params = {
    "github/token"         = "Fine-grained GitHub token (Contents: read/write on the allowed repos only)"
    "github/shared-secret" = "Secret Claude sends in the x-api-key header for the /github connector"
    # "discord/bot-token"     = "Discord bot token"
    # "discord/shared-secret" = "Secret Claude sends for the /discord connector"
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
  runtime          = "python3.12"
  handler          = "app.handler"
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  timeout          = 20
  memory_size      = 128

  environment {
    variables = {
      # GitHub connector
      ALLOWED_REPOS                = join(",", var.allowed_repos)
      WRITE_BRANCH                 = var.write_branch
      WRITE_PATH_PREFIXES          = join(",", var.write_path_prefixes)
      GITHUB_TOKEN_PARAM           = aws_ssm_parameter.secret["github/token"].name
      GITHUB_SHARED_SECRET_PARAM   = aws_ssm_parameter.secret["github/shared-secret"].name
    }
  }

  depends_on = [aws_cloudwatch_log_group.lambda, aws_iam_role_policy_attachment.logs]
}

# ---- public URL. Each connector lives on its own path and checks its own shared secret inside the function.
resource "aws_lambda_function_url" "this" {
  function_name      = aws_lambda_function.this.function_name
  authorization_type = "NONE"
}

# Since Oct 2025 a NONE-auth function URL needs BOTH permissions.
resource "aws_lambda_permission" "url" {
  statement_id           = "AllowPublicInvokeFunctionUrl"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.this.function_name
  principal              = "*"
  function_url_auth_type = "NONE"
}

resource "aws_lambda_permission" "url_invoke" {
  statement_id             = "AllowPublicInvokeViaFunctionUrl"
  action                   = "lambda:InvokeFunction"
  function_name            = aws_lambda_function.this.function_name
  principal                = "*"
  invoked_via_function_url = true
}
