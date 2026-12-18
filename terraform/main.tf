provider "aws" {
  region = "us-east-1"
}

variable "primary_dns_name" {
  type    = string
  default = "primary-alb.example.internal"
}

variable "dr_dns_name" {
  type    = string
  default = "dr-alb.example.internal"
}

variable "domain" {
  type    = string
  default = "payments.example.com"
}

resource "aws_kms_key" "secrets" {
  description         = "payments db credentials"
  enable_key_rotation = true
}

resource "aws_secretsmanager_secret" "db" {
  name       = "payments/db"
  kms_key_id = aws_kms_key.secrets.arn
}

resource "aws_sqs_queue" "settlement_dlq" {
  name                    = "settlement-dlq"
  sqs_managed_sse_enabled = true
}

resource "aws_sqs_queue" "settlement" {
  name                       = "settlement"
  visibility_timeout_seconds = 60
  sqs_managed_sse_enabled    = true
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.settlement_dlq.arn
    maxReceiveCount     = 3
  })
}

resource "aws_dynamodb_table" "idempotency" {
  name         = "payment-idempotency"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  attribute {
    name = "pk"
    type = "S"
  }
  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }
  point_in_time_recovery {
    enabled = true
  }
}

resource "aws_route53_zone" "primary" {
  name = var.domain
}

resource "aws_route53_health_check" "primary" {
  fqdn              = var.primary_dns_name
  port              = 443
  type              = "HTTPS"
  resource_path     = "/health"
  failure_threshold = 2
  request_interval  = 10
}

resource "aws_route53_record" "primary" {
  zone_id         = aws_route53_zone.primary.zone_id
  name            = "api.${var.domain}"
  type            = "CNAME"
  ttl             = 30
  records         = [var.primary_dns_name]
  set_identifier  = "primary"
  health_check_id = aws_route53_health_check.primary.id
  failover_routing_policy {
    type = "PRIMARY"
  }
}

resource "aws_route53_record" "dr" {
  zone_id        = aws_route53_zone.primary.zone_id
  name           = "api.${var.domain}"
  type           = "CNAME"
  ttl            = 30
  records        = [var.dr_dns_name]
  set_identifier = "dr"
  failover_routing_policy {
    type = "SECONDARY"
  }
}

resource "aws_cloudwatch_metric_alarm" "rollback_5xx" {
  alarm_name          = "api-5xx-rollback"
  namespace           = "AWS/ApplicationELB"
  metric_name         = "HTTPCode_Target_5XX_Count"
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 2
  threshold           = 10
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}

data "aws_iam_policy_document" "fis_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["fis.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "fis" {
  name               = "payments-fis"
  assume_role_policy = data.aws_iam_policy_document.fis_assume.json
}

resource "aws_iam_role_policy" "fis" {
  role = aws_iam_role.fis.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = ["ecs:StopTask", "ecs:ListTasks", "ecs:DescribeTasks"], Resource = "*" }]
  })
}

resource "aws_fis_experiment_template" "stop_tasks" {
  description = "Stop 50% of API tasks and watch failover and rollback behaviour"
  role_arn    = aws_iam_role.fis.arn
  stop_condition {
    source = "aws:cloudwatch:alarm"
    value  = aws_cloudwatch_metric_alarm.rollback_5xx.arn
  }
  action {
    name      = "stop-tasks"
    action_id = "aws:ecs:stop-task"
    target {
      key   = "Tasks"
      value = "api-tasks"
    }
  }
  target {
    name           = "api-tasks"
    resource_type  = "aws:ecs:task"
    selection_mode = "PERCENT(50)"
    parameters = {
      cluster = "payments"
      service = "api"
    }
  }
}
