variable "region" {
  description = "Região da AWS (a mesma do RDS de destino)."
  type        = string
  default     = "us-east-2"
}

variable "ambiente" {
  description = "Sufixo de nomes (log group, prefixo no Parameter Store) e dimensão Ambiente das métricas."
  type        = string
  default     = "prod"
}

# -----------------------------------------------------------------------------
# Rede: a task precisa de saída para a internet (MyTrain, 443) e alcançar o RDS (5432).
# -----------------------------------------------------------------------------
variable "vpc_id" {
  description = "VPC onde a task roda (a mesma do RDS ou com rota até ele)."
  type        = string
}

variable "subnet_ids" {
  description = "Subnets da task. Privadas com NAT (assign_public_ip = false) ou públicas (assign_public_ip = true)."
  type        = list(string)
}

variable "assign_public_ip" {
  description = "true se as subnets forem públicas e sem NAT (a task precisa de IP público para sair para a internet)."
  type        = bool
  default     = false
}

variable "rds_security_group_id" {
  description = "Security group do RDS. Se informado, ganha uma regra de entrada 5432 vinda da task. Vazio = não mexe."
  type        = string
  default     = ""
}

variable "ecs_cluster_arn" {
  description = "Cluster ECS existente. Vazio = cria o cluster quasar-jobs-<ambiente>."
  type        = string
  default     = ""
}

# -----------------------------------------------------------------------------
# Agenda e tamanho
# -----------------------------------------------------------------------------
variable "agenda" {
  description = "Expressão do EventBridge Scheduler (R1: a cada 30 min). :05 e :35 dão tempo de a leitura horária chegar ao MyTrain (ela é recebida entre :56 e :59)."
  type        = string
  default     = "cron(5,35 * * * ? *)"
}

variable "agenda_ativa" {
  description = "false pausa o job sem destruir nada."
  type        = bool
  default     = true
}

variable "cpu" {
  type    = number
  default = 256
}

variable "memoria" {
  type    = number
  default = 512
}

variable "imagem_tag_inicial" {
  description = "Tag usada nas revisões da task registradas pelo Terraform. A esteira registra revisões com a tag do commit (:sha)."
  type        = string
  default     = "latest"
}

# -----------------------------------------------------------------------------
# Esteira
# -----------------------------------------------------------------------------
variable "github_repo" {
  description = "Repositório que faz deploy (owner/nome)."
  type        = string
  default     = "Quasar-Space/quasar-termometria-cron"
}

# -----------------------------------------------------------------------------
# Configuração do job
# -----------------------------------------------------------------------------
variable "config" {
  description = "Configuração NÃO sensível, gravada como String no Parameter Store e injetada na task. Os segredos (MYTRAIN_ID, MYTRAIN_USUARIO, MYTRAIN_SENHA, DB_PASSWORD) são SecureString criados fora do Terraform — ver README."
  type        = map(string)
  default = {
    DB_HOST             = "quasar-desliz-prod-v4.cvo1zui2ywxt.us-east-2.rds.amazonaws.com"
    DB_PORT             = "5432"
    DB_NAME             = "quasar_infra_db"
    DB_USER             = "ubuntu"
    DB_SCHEMA           = "mrs"
    PONTOS_TABELA       = "pontos_termometros"
    PONTOS_COLUNA       = ""
    PONTOS_CHAVE_SENSOR = "id_local"
    HISTORICO_DESDE     = "2026-09"
    MIN_PAUSA_S         = "1"
    TIMEOUT_S           = "60"
    TENTATIVAS          = "3"
  }
}

variable "segredos" {
  description = "Nomes dos SecureString (sob /termometria-cron/<ambiente>/) que a task recebe como variáveis de ambiente."
  type        = list(string)
  default     = ["MYTRAIN_ID", "MYTRAIN_USUARIO", "MYTRAIN_SENHA", "DB_PASSWORD"]
}
