terraform {
  required_version = ">= 1.10"

  required_providers {
    aws     = { source = "hashicorp/aws", version = "~> 6.0" }
    archive = { source = "hashicorp/archive", version = "~> 2.7" }
  }

  # Estado remoto en S3 con bloqueo nativo (use_lockfile, sin DynamoDB).
  # Valores en backend.hcl:  terraform init -backend-config=backend.hcl
  backend "s3" {
    key          = "main.tfstate"
    use_lockfile = true
    encrypt      = true
  }
}

# Todo lo que crea este Terraform sale etiquetado, para separar sus costos de los demás proyectos.
provider "aws" {
  region = var.region
  default_tags { tags = { project = "sports-schedule" } }
}

data "aws_caller_identity" "me" {}
