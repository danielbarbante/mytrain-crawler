data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  nome       = "termometria-cron"
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  ssm_prefix = "/${local.nome}/${var.ambiente}"
  log_group  = "/${local.nome}/${var.ambiente}"
  namespace  = "Quasar/TermometriaCron"
  familia    = "${local.nome}-${var.ambiente}"
  cluster    = var.ecs_cluster_arn != "" ? var.ecs_cluster_arn : aws_ecs_cluster.this[0].arn
  ssm_arn    = "arn:${local.partition}:ssm:${var.region}:${local.account_id}:parameter${local.ssm_prefix}"

  # Configuração e segredos chegam à task como variáveis de ambiente lidas do Parameter Store.
  # PONTOS_COLUNA vazio não pode virar parâmetro (o SSM não aceita valor vazio): fica de fora e vale o padrão do código.
  config_nao_vazia = { for k, v in var.config : k => v if v != "" }
  variaveis = concat(
    [for k in sort(keys(local.config_nao_vazia)) : { name = k, valueFrom = "${local.ssm_arn}/${k}" }],
    [for k in var.segredos : { name = k, valueFrom = "${local.ssm_arn}/${k}" }],
  )
}

# -----------------------------------------------------------------------------
# Imagem
# -----------------------------------------------------------------------------
resource "aws_ecr_repository" "this" {
  name                 = "quasar-${local.nome}"
  image_tag_mutability = "MUTABLE" # :latest anda a cada deploy; :<sha> nunca muda

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "this" {
  repository = aws_ecr_repository.this.name
  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "Imagens sem tag somem em 1 dia"
        selection    = { tagStatus = "untagged", countType = "sinceImagePushed", countUnit = "days", countNumber = 1 }
        action       = { type = "expire" }
      },
      {
        rulePriority = 2
        description  = "Guarda as 15 últimas imagens com tag (rollback)"
        selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 15 }
        action       = { type = "expire" }
      },
    ]
  })
}

# -----------------------------------------------------------------------------
# Logs (as métricas saem dos logs no formato EMF) e configuração
# -----------------------------------------------------------------------------
resource "aws_cloudwatch_log_group" "this" {
  name              = local.log_group
  retention_in_days = 30
}

resource "aws_ssm_parameter" "config" {
  for_each = local.config_nao_vazia

  name  = "${local.ssm_prefix}/${each.key}"
  type  = "String"
  value = each.value
}

resource "aws_ssm_parameter" "ambiente" {
  name  = "${local.ssm_prefix}/AMBIENTE"
  type  = "String"
  value = var.ambiente
}

# -----------------------------------------------------------------------------
# ECS: cluster, papéis e task definition
# -----------------------------------------------------------------------------
resource "aws_ecs_cluster" "this" {
  count = var.ecs_cluster_arn == "" ? 1 : 0
  name  = "quasar-jobs-${var.ambiente}"

  setting {
    name  = "containerInsights"
    value = "disabled"
  }
}

data "aws_iam_policy_document" "ecs_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

# Papel de execução: o agente do ECS usa para puxar a imagem, escrever o log e ler os parâmetros.
resource "aws_iam_role" "execucao" {
  name               = "${local.familia}-execucao"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy_attachment" "execucao_padrao" {
  role       = aws_iam_role.execucao.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

data "aws_iam_policy_document" "execucao" {
  statement {
    sid       = "LerConfiguracao"
    actions   = ["ssm:GetParameters"]
    resources = ["${local.ssm_arn}/*"]
  }

  statement {
    sid       = "DecifrarSegredos"
    actions   = ["kms:Decrypt"]
    resources = ["arn:${local.partition}:kms:${var.region}:${local.account_id}:key/*"]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["ssm.${var.region}.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "execucao" {
  name   = "parametros"
  role   = aws_iam_role.execucao.id
  policy = data.aws_iam_policy_document.execucao.json
}

# Papel da task: o código não chama nenhuma API da AWS (métricas saem pelo log), então nenhuma permissão.
resource "aws_iam_role" "task" {
  name               = "${local.familia}-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_ecs_task_definition" "this" {
  family                   = local.familia
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.cpu
  memory                   = var.memoria
  execution_role_arn       = aws_iam_role.execucao.arn
  task_role_arn            = aws_iam_role.task.arn
  skip_destroy             = true # revisões antigas ficam para rollback

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  container_definitions = jsonencode([
    {
      name                   = local.nome
      image                  = "${aws_ecr_repository.this.repository_url}:${var.imagem_tag_inicial}"
      essential              = true
      readonlyRootFilesystem = true
      secrets                = local.variaveis
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.this.name
          awslogs-region        = var.region
          awslogs-stream-prefix = "task"
        }
      }
    }
  ])

  depends_on = [aws_ssm_parameter.config, aws_ssm_parameter.ambiente]
}

# -----------------------------------------------------------------------------
# Rede
# -----------------------------------------------------------------------------
resource "aws_security_group" "task" {
  name        = "${local.familia}-task"
  description = "termometria-cron: so saida (MyTrain 443, RDS 5432, ECR/SSM/logs 443)"
  vpc_id      = var.vpc_id
}

resource "aws_vpc_security_group_egress_rule" "https" {
  security_group_id = aws_security_group.task.id
  description       = "MyTrain, ECR, SSM, CloudWatch Logs"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_egress_rule" "postgres" {
  security_group_id = aws_security_group.task.id
  description       = "RDS"
  ip_protocol       = "tcp"
  from_port         = 5432
  to_port           = 5432
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_egress_rule" "dns" {
  security_group_id = aws_security_group.task.id
  description       = "DNS"
  ip_protocol       = "udp"
  from_port         = 53
  to_port           = 53
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_ingress_rule" "rds" {
  count                        = var.rds_security_group_id != "" ? 1 : 0
  security_group_id            = var.rds_security_group_id
  description                  = "termometria-cron (${var.ambiente})"
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = aws_security_group.task.id
}

# -----------------------------------------------------------------------------
# Agenda: EventBridge Scheduler → ECS RunTask (R1). O alvo aponta para a FAMÍLIA, sem revisão, para o RunTask
# usar sempre a revisão ACTIVE mais recente (a que a esteira acabou de registrar).
# -----------------------------------------------------------------------------
data "aws_iam_policy_document" "scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "scheduler" {
  name               = "${local.familia}-scheduler"
  assume_role_policy = data.aws_iam_policy_document.scheduler_assume.json
}

data "aws_iam_policy_document" "scheduler" {
  statement {
    sid     = "RodarTask"
    actions = ["ecs:RunTask"]
    resources = [
      "arn:${local.partition}:ecs:${var.region}:${local.account_id}:task-definition/${local.familia}",
      "arn:${local.partition}:ecs:${var.region}:${local.account_id}:task-definition/${local.familia}:*",
    ]
    condition {
      test     = "ArnLike"
      variable = "ecs:cluster"
      values   = [local.cluster]
    }
  }

  statement {
    sid       = "PassarPapeis"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.execucao.arn, aws_iam_role.task.arn]
  }
}

resource "aws_iam_role_policy" "scheduler" {
  name   = "run-task"
  role   = aws_iam_role.scheduler.id
  policy = data.aws_iam_policy_document.scheduler.json
}

resource "aws_scheduler_schedule" "this" {
  name                         = local.familia
  description                  = "Coleta de termometria de trilho do MyTrain (MRS) a cada 30 min"
  schedule_expression          = var.agenda
  schedule_expression_timezone = "America/Sao_Paulo"
  state                        = var.agenda_ativa ? "ENABLED" : "DISABLED"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = local.cluster
    role_arn = aws_iam_role.scheduler.arn

    ecs_parameters {
      task_definition_arn = "arn:${local.partition}:ecs:${var.region}:${local.account_id}:task-definition/${local.familia}"
      launch_type         = "FARGATE"
      platform_version    = "LATEST"
      task_count          = 1

      network_configuration {
        subnets          = var.subnet_ids
        security_groups  = [aws_security_group.task.id]
        assign_public_ip = var.assign_public_ip
      }
    }

    # Sem nova tentativa: a próxima rodada vem em 30 min e o lock evita sobreposição.
    retry_policy {
      maximum_retry_attempts       = 0
      maximum_event_age_in_seconds = 300
    }
  }

  depends_on = [aws_ecs_task_definition.this]
}

# -----------------------------------------------------------------------------
# Papel da esteira (GitHub Actions, OIDC): publica a imagem, registra a revisão nova da task e roda o init-db.
# -----------------------------------------------------------------------------
data "aws_iam_openid_connect_provider" "github" {
  url = "https://token.actions.githubusercontent.com"
}

data "aws_iam_policy_document" "github_assume" {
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
    # A org inclui os IDs no `sub` (repo:Org@ID/repo@ID:...), então os dois padrões. Só a main deploya.
    condition {
      test     = "StringLike"
      variable = "token.actions.githubusercontent.com:sub"
      values = [
        "repo:${var.github_repo}:ref:refs/heads/main",
        "repo:${replace(var.github_repo, "/", "@*/")}@*:ref:refs/heads/main",
      ]
    }
  }
}

resource "aws_iam_role" "github" {
  name               = "quasar-${local.nome}-github-actions"
  assume_role_policy = data.aws_iam_policy_document.github_assume.json
}

data "aws_iam_policy_document" "github" {
  statement {
    sid       = "LoginNoECR"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid = "PublicarImagem"
    actions = [
      "ecr:BatchCheckLayerAvailability", "ecr:GetDownloadUrlForLayer", "ecr:BatchGetImage",
      "ecr:InitiateLayerUpload", "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage",
      "ecr:DescribeImages",
    ]
    resources = [aws_ecr_repository.this.arn]
  }

  statement {
    sid       = "RegistrarRevisao"
    actions   = ["ecs:DescribeTaskDefinition", "ecs:RegisterTaskDefinition", "ecs:TagResource"]
    resources = ["*"] # RegisterTaskDefinition não aceita restrição por recurso
  }

  statement {
    sid     = "RodarInitDb"
    actions = ["ecs:RunTask"]
    resources = [
      "arn:${local.partition}:ecs:${var.region}:${local.account_id}:task-definition/${local.familia}:*",
    ]
    condition {
      test     = "ArnLike"
      variable = "ecs:cluster"
      values   = [local.cluster]
    }
  }

  statement {
    sid       = "AcompanharTask"
    actions   = ["ecs:DescribeTasks"]
    resources = ["*"]
  }

  statement {
    sid       = "LerAgenda"
    actions   = ["scheduler:GetSchedule"]
    resources = [aws_scheduler_schedule.this.arn]
  }

  statement {
    sid       = "PassarPapeis"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.execucao.arn, aws_iam_role.task.arn]
  }

  statement {
    sid       = "LerLogDoInitDb"
    actions   = ["logs:GetLogEvents", "logs:FilterLogEvents"]
    resources = ["${aws_cloudwatch_log_group.this.arn}:*"]
  }
}

resource "aws_iam_role_policy" "github" {
  name   = "deploy"
  role   = aws_iam_role.github.id
  policy = data.aws_iam_policy_document.github.json
}
