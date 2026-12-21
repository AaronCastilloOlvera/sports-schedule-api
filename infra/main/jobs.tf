# Jobs en segundo plano (lo que hace orchestrator.py en Railway), con el mismo zip que el API.
# Cada invocación corre una tarea de lambda_jobs.py: {"task": "..."}.
#   - Live update: EventBridge Scheduler cada 5 min.
#   - Pipeline nocturno: Step Functions corre una tarea por paso, cada una con sus 15 min.
# Los horarios quedan apagados mientras var.jobs_enabled sea false.
locals {
  jobs_name        = "${var.name}-jobs"
  jobs_ssm_prefix  = "/${var.name}/jobs" # lo que solo usan los jobs (Telegram); el resto viene de /api
  schedules_state  = var.jobs_enabled ? "ENABLED" : "DISABLED"
  ssm_param_prefix = "arn:aws:ssm:${var.region}:${data.aws_caller_identity.me.account_id}:parameter"
}

resource "aws_cloudwatch_log_group" "jobs" {
  name              = "/aws/lambda/${local.jobs_name}"
  retention_in_days = 14
}

resource "aws_iam_role" "jobs" {
  name = local.jobs_name
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" } }]
  })
}

resource "aws_iam_role_policy" "jobs" {
  role = aws_iam_role.jobs.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Sid = "Logs", Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"], Resource = "${aws_cloudwatch_log_group.jobs.arn}:*" },
      {
        Sid      = "Secrets"
        Effect   = "Allow"
        Action   = "ssm:GetParametersByPath"
        Resource = ["${local.ssm_param_prefix}${local.ssm_prefix}", "${local.ssm_param_prefix}${local.jobs_ssm_prefix}"]
      },
    ]
  })
}

resource "aws_lambda_function" "jobs" {
  function_name    = local.jobs_name
  role             = aws_iam_role.jobs.arn
  runtime          = "python3.13"
  architectures    = ["arm64"]
  handler          = "lambda_jobs.handler"
  filename         = data.archive_file.api.output_path
  source_code_hash = data.archive_file.api.output_base64sha256
  timeout          = 900 # el máximo de Lambda; los persist paran 2 min antes
  memory_size      = 512

  environment {
    variables = {
      SSM_PREFIX = "${local.ssm_prefix},${local.jobs_ssm_prefix}"
    }
  }
  depends_on = [aws_cloudwatch_log_group.jobs]
}

# ---------- Pipeline nocturno ----------
locals {
  # Un paso que invoca una tarea. Si la tarea falla, el pipeline sigue con el siguiente paso
  # (como en Railway: un radar que truena no debe frenar el persist).
  retry_lambda = [{
    ErrorEquals     = ["Lambda.ServiceException", "Lambda.AWSLambdaException", "Lambda.SdkClientException", "Lambda.TooManyRequestsException"]
    IntervalSeconds = 10
    MaxAttempts     = 2
    BackoffRate     = 2
  }]
  task = { for t in [
    "prewarm_schedules", "live_windows", "prewarm_odds", "prewarm_scout",
    "prewarm_mlb_radar", "prewarm_nfl_radar", "prewarm_nba_radar",
    "persist_finished", "persist_recent", "persist_h2h",
    ] : t => {
    Type       = "Task"
    Resource   = "arn:aws:states:::lambda:invoke"
    Parameters = { FunctionName = aws_lambda_function.jobs.arn, Payload = { task = t } }
    ResultPath = null
    Retry      = local.retry_lambda
  } }
  # Un paso que corre solo dentro de una rama del Parallel.
  branch = { for t in ["live_windows", "prewarm_mlb_radar", "prewarm_nfl_radar", "prewarm_nba_radar"] : t => {
    StartAt = t
    States  = { (t) = merge(local.task[t], { End = true, Catch = [{ ErrorEquals = ["States.ALL"], ResultPath = null, Next = "${t}_failed" }] }), "${t}_failed" = { Type = "Pass", End = true } }
  } }
}

resource "aws_sfn_state_machine" "nightly" {
  name     = "${var.name}-nightly"
  role_arn = aws_iam_role.nightly.arn
  definition = jsonencode({
    Comment = "Pipeline nocturno: prepara Redis y después guarda partidos en la BD."
    StartAt = "prewarm_schedules"
    States = {
      prewarm_schedules = merge(local.task.prewarm_schedules, {
        Next  = "prep"
        Catch = [{ ErrorEquals = ["States.ALL"], ResultPath = null, Next = "prep" }]
      })
      # Todo esto solo necesita los partidos del día que dejó el paso anterior en Redis.
      prep = {
        Type       = "Parallel"
        ResultPath = null
        Next       = "persist_budget"
        Catch      = [{ ErrorEquals = ["States.ALL"], ResultPath = null, Next = "persist_budget" }]
        Branches = [
          local.branch.live_windows,
          {
            # El radar de fútbol usa los momios que deja prewarm_odds.
            StartAt = "prewarm_odds"
            States = {
              prewarm_odds = merge(local.task.prewarm_odds, {
                Next  = "prewarm_scout"
                Catch = [{ ErrorEquals = ["States.ALL"], ResultPath = null, Next = "prewarm_scout" }]
              })
              prewarm_scout = merge(local.task.prewarm_scout, {
                End   = true
                Catch = [{ ErrorEquals = ["States.ALL"], ResultPath = null, Next = "prewarm_scout_failed" }]
              })
              prewarm_scout_failed = { Type = "Pass", End = true }
            }
          },
          local.branch.prewarm_mlb_radar,
          local.branch.prewarm_nfl_radar,
          local.branch.prewarm_nba_radar,
        ]
      }
      # No guarda nada sin llamadas suficientes de API-Sports (plan vencido = 100 al día).
      persist_budget = {
        Type           = "Task"
        Resource       = "arn:aws:states:::lambda:invoke"
        Parameters     = { FunctionName = aws_lambda_function.jobs.arn, Payload = { task = "persist_budget" } }
        ResultSelector = { "ok.$" = "$.Payload.ok" }
        ResultPath     = "$.budget"
        Retry          = local.retry_lambda
        Next           = "can_persist"
        Catch          = [{ ErrorEquals = ["States.ALL"], ResultPath = null, Next = "done" }]
      }
      can_persist = {
        Type    = "Choice"
        Choices = [{ Variable = "$.budget.ok", BooleanEquals = true, Next = "persist_finished" }]
        Default = "done"
      }
      # Uno tras otro: en paralelo se saltarían la pausa entre llamadas a API-Sports.
      persist_finished = merge(local.task.persist_finished, {
        Next  = "persist_recent"
        Catch = [{ ErrorEquals = ["States.ALL"], ResultPath = null, Next = "persist_recent" }]
      })
      persist_recent = merge(local.task.persist_recent, {
        Next  = "persist_h2h"
        Catch = [{ ErrorEquals = ["States.ALL"], ResultPath = null, Next = "persist_h2h" }]
      })
      persist_h2h = merge(local.task.persist_h2h, {
        Next  = "done"
        Catch = [{ ErrorEquals = ["States.ALL"], ResultPath = null, Next = "done" }]
      })
      done = { Type = "Succeed" }
    }
  })
}

resource "aws_iam_role" "nightly" {
  name = "${var.name}-nightly"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "states.amazonaws.com" } }]
  })
}

resource "aws_iam_role_policy" "nightly" {
  role = aws_iam_role.nightly.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "lambda:InvokeFunction", Resource = [aws_lambda_function.jobs.arn, "${aws_lambda_function.jobs.arn}:*"] }]
  })
}

# ---------- Horarios ----------
resource "aws_iam_role" "jobs_scheduler" {
  name = "${local.jobs_name}-scheduler"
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

resource "aws_iam_role_policy" "jobs_scheduler" {
  role = aws_iam_role.jobs_scheduler.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.jobs.arn },
      { Effect = "Allow", Action = "states:StartExecution", Resource = aws_sfn_state_machine.nightly.arn },
    ]
  })
}

resource "aws_scheduler_schedule" "live_update" {
  name                = "${local.jobs_name}-live-update"
  schedule_expression = "rate(5 minutes)"
  state               = local.schedules_state

  flexible_time_window { mode = "OFF" }

  target {
    arn      = aws_lambda_function.jobs.arn
    role_arn = aws_iam_role.jobs_scheduler.arn
    input    = jsonencode({ task = "live_update" })
    retry_policy { maximum_retry_attempts = 0 } # el siguiente tick llega en 5 min
  }
}

resource "aws_scheduler_schedule" "nightly" {
  name                         = "${var.name}-nightly"
  schedule_expression          = "cron(15 0 * * ? *)"
  schedule_expression_timezone = "America/Mexico_City"
  state                        = local.schedules_state

  flexible_time_window { mode = "OFF" }

  target {
    arn      = aws_sfn_state_machine.nightly.arn
    role_arn = aws_iam_role.jobs_scheduler.arn
    input    = jsonencode({})
  }
}
