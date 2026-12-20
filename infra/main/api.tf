# API (FastAPI) en Lambda con URL pública. El login de la app protege las rutas, igual que en Railway.
# scripts/build_lambda.sh arma build/lambda antes de plan/apply.
locals {
  api_name   = "${var.name}-api"
  ssm_prefix = "/${var.name}/api"
}

data "archive_file" "api" {
  type             = "zip"
  source_dir       = "${path.module}/../../build/lambda"
  output_path      = "${path.module}/../../build/api.zip"
  output_file_mode = "0644"
}

resource "aws_cloudwatch_log_group" "api" {
  name              = "/aws/lambda/${local.api_name}"
  retention_in_days = 14
}

resource "aws_iam_role" "api" {
  name = local.api_name
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" } }]
  })
}

resource "aws_iam_role_policy" "api" {
  role = aws_iam_role.api.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Sid = "Logs", Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"], Resource = "${aws_cloudwatch_log_group.api.arn}:*" },
      # Los secretos los sube scripts/aws_secrets.py; no están aquí para que sus valores no queden en el estado.
      { Sid = "Secrets", Effect = "Allow", Action = "ssm:GetParametersByPath", Resource = "arn:aws:ssm:${var.region}:${data.aws_caller_identity.me.account_id}:parameter${local.ssm_prefix}" },
    ]
  })
}

resource "aws_lambda_function" "api" {
  function_name    = local.api_name
  role             = aws_iam_role.api.arn
  runtime          = "python3.13"
  architectures    = ["arm64"]
  handler          = "lambda_api.handler"
  filename         = data.archive_file.api.output_path
  source_code_hash = data.archive_file.api.output_base64sha256
  timeout          = 120
  memory_size      = 1024 # más memoria = más CPU: arranca más rápido

  environment {
    variables = {
      SSM_PREFIX      = local.ssm_prefix
      ALLOWED_ORIGINS = join(",", ["https://${aws_cloudfront_distribution.front.domain_name}", var.local_dev_origin])
    }
  }
  depends_on = [aws_cloudwatch_log_group.api]
}

resource "aws_lambda_function_url" "api" {
  function_name      = aws_lambda_function.api.function_name
  authorization_type = "NONE"
}

# Una URL pública necesita los dos permisos.
resource "aws_lambda_permission" "api_url" {
  statement_id           = "AllowPublicFunctionUrl"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.api.function_name
  principal              = "*"
  function_url_auth_type = "NONE"
}

resource "aws_lambda_permission" "api_url_invoke" {
  statement_id             = "AllowInvokeViaFunctionUrl"
  action                   = "lambda:InvokeFunction"
  function_name            = aws_lambda_function.api.function_name
  principal                = "*"
  invoked_via_function_url = true
}

# ---------- Despertador: evita casi todos los arranques en frío ----------
resource "aws_iam_role" "scheduler" {
  name = "${var.name}-scheduler"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "scheduler.amazonaws.com" }
      Condition = { StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.me.account_id } }
    }]
  })
}

resource "aws_iam_role_policy" "scheduler" {
  role = aws_iam_role.scheduler.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.api.arn }]
  })
}

resource "aws_scheduler_schedule" "api_warmup" {
  name                = "${local.api_name}-warmup"
  schedule_expression = "rate(5 minutes)"

  flexible_time_window { mode = "OFF" }

  target {
    arn      = aws_lambda_function.api.arn
    role_arn = aws_iam_role.scheduler.arn
    input    = jsonencode({ warmup = true })
    retry_policy { maximum_retry_attempts = 0 }
  }
}
