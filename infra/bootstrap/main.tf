# Se corre UNA sola vez desde tu compu (perfil de administrador). Crea el bucket donde vive el estado de Terraform
# de este proyecto y los roles que usan las pipelines de GitHub:
#   - "plan"   → solo lectura, para los Pull Requests de sports-schedule-api
#   - "deploy" → administrador, solo para main de sports-schedule-api (terraform apply)
#   - "front"  → solo publicar en el bucket y CloudFront del front, para main de sports-schedule
#
# La conexión OIDC con GitHub ya existe y solo puede haber una por cuenta de AWS: aquí solo se lee.
#
# Su propio estado queda local (infra/bootstrap/terraform.tfstate): no lo borres.
terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 6.0" }
  }
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "github_owner" {
  type    = string
  default = "AaronCastilloOlvera"
}

variable "github_owner_id" {
  type        = string
  default     = "57740438"
  description = "ID numérico (inmutable) del dueño de los repos: https://api.github.com/users/<usuario>"
}

variable "front_bucket" {
  type    = string
  default = "sports-schedule-frontend"
}

variable "front_distribution_id" {
  type    = string
  default = "E222MP48EFJG2U"
}

provider "aws" {
  region = var.region
  default_tags { tags = { project = "sports-schedule" } }
}

data "aws_caller_identity" "me" {}

data "aws_iam_openid_connect_provider" "github" {
  url = "https://token.actions.githubusercontent.com"
}

locals {
  account_id = data.aws_caller_identity.me.account_id

  # Quién puede asumir cada rol: solo ese repo, y solo en ese contexto.
  roles = {
    plan   = { repo = "sports-schedule-api", context = "pull_request" }
    deploy = { repo = "sports-schedule-api", context = "ref:refs/heads/main" }
    front  = { repo = "sports-schedule", context = "ref:refs/heads/main" }
  }
}

# ---------- Estado de Terraform ----------
resource "aws_s3_bucket" "tfstate" {
  bucket = "sports-schedule-tfstate-${local.account_id}"
  lifecycle { prevent_destroy = true }
}

resource "aws_s3_bucket_versioning" "tfstate" {
  bucket = aws_s3_bucket.tfstate.id
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "tfstate" {
  bucket = aws_s3_bucket.tfstate.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}

resource "aws_s3_bucket_public_access_block" "tfstate" {
  bucket                  = aws_s3_bucket.tfstate.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# ---------- GitHub Actions → AWS por OIDC (sin access keys) ----------
data "aws_iam_policy_document" "trust" {
  for_each = local.roles
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [data.aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    # GitHub tiene dos formatos de "sub" (clásico e inmutable, con IDs); se aceptan ambos.
    condition {
      test     = "StringLike"
      variable = "token.actions.githubusercontent.com:sub"
      values = [
        "repo:${var.github_owner}/${each.value.repo}:${each.value.context}",
        "repo:${var.github_owner}@${var.github_owner_id}/${each.value.repo}@*:${each.value.context}",
      ]
    }
  }
}

resource "aws_iam_role" "github" {
  for_each             = data.aws_iam_policy_document.trust
  name                 = "sports-schedule-github-${each.key}"
  assume_role_policy   = each.value.json
  max_session_duration = 3600
}

# Deploy: Terraform va a crear IAM, Lambdas, DynamoDB, etc. → administrador.
resource "aws_iam_role_policy_attachment" "deploy_admin" {
  role       = aws_iam_role.github["deploy"].name
  policy_arn = "arn:aws:iam::aws:policy/AdministratorAccess"
}

# Plan: solo lectura + el bloqueo del estado de este proyecto.
resource "aws_iam_role_policy_attachment" "plan_readonly" {
  role       = aws_iam_role.github["plan"].name
  policy_arn = "arn:aws:iam::aws:policy/ReadOnlyAccess"
}

resource "aws_iam_role_policy" "plan_lock" {
  role = aws_iam_role.github["plan"].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "StateLock"
      Effect   = "Allow"
      Action   = ["s3:PutObject", "s3:DeleteObject"]
      Resource = "${aws_s3_bucket.tfstate.arn}/*.tflock"
    }]
  })
}

# Front: lo mínimo para subir el build e invalidar el caché.
resource "aws_iam_role_policy" "front_publish" {
  role = aws_iam_role.github["front"].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Sid = "List", Effect = "Allow", Action = "s3:ListBucket", Resource = "arn:aws:s3:::${var.front_bucket}" },
      { Sid = "Publish", Effect = "Allow", Action = ["s3:PutObject", "s3:DeleteObject"], Resource = "arn:aws:s3:::${var.front_bucket}/*" },
      { Sid = "Invalidate", Effect = "Allow", Action = "cloudfront:CreateInvalidation", Resource = "arn:aws:cloudfront::${local.account_id}:distribution/${var.front_distribution_id}" },
    ]
  })
}

# ---------- Lo que va en GitHub → Settings → Secrets and variables → Actions → Variables ----------
output "variables_sports_schedule_api" {
  value = {
    AWS_REGION          = var.region
    TF_STATE_BUCKET     = aws_s3_bucket.tfstate.bucket
    AWS_PLAN_ROLE_ARN   = aws_iam_role.github["plan"].arn
    AWS_DEPLOY_ROLE_ARN = aws_iam_role.github["deploy"].arn
  }
}

output "variables_sports_schedule" {
  value = {
    AWS_REGION            = var.region
    AWS_FRONT_ROLE_ARN    = aws_iam_role.github["front"].arn
    FRONT_BUCKET          = var.front_bucket
    FRONT_DISTRIBUTION_ID = var.front_distribution_id
    VITE_API_HOST         = "https://sports-schedule-api-devl.up.railway.app"
  }
}
