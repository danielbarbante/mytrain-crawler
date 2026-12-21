output "ecr_repository_url" {
  value = aws_ecr_repository.this.repository_url
}

output "cluster_arn" {
  value = local.cluster
}

output "task_definition_family" {
  value = aws_ecs_task_definition.this.family
}

output "task_security_group_id" {
  value = aws_security_group.task.id
}

output "github_actions_role_arn" {
  value = aws_iam_role.github.arn
}

output "log_group" {
  value = aws_cloudwatch_log_group.this.name
}

output "ssm_prefix" {
  value = local.ssm_prefix
}

output "schedule_name" {
  value = aws_scheduler_schedule.this.name
}
