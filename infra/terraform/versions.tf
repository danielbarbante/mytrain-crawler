# Infra do termometria-cron na AWS: imagem (ECR), task agendada no ECS Fargate (EventBridge Scheduler),
# logs/métricas, configuração no Parameter Store e o papel OIDC da esteira do GitHub.
#
# Estado remoto no bucket da org (o mesmo do webtrack-cron). Inicialize com:
#   terraform init -backend-config=backend.hcl
terraform {
  required_version = ">= 1.11"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  backend "s3" {
    use_lockfile = true
    encrypt      = true
  }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project   = "quasar-termometria-cron"
      Cliente   = "mrs"
      ManagedBy = "terraform"
    }
  }
}
