# Optional, independent state machine for mutually-exclusive lifecycle work.
# No IAM actor, EC2 StopInstances capability or scheduled jobs are granted here.
# Explicitly disabled until a protected, reviewed Terraform plan is approved.
variable "enable_lifecycle_lock" {
  type        = bool
  default     = false
  description = "Provision the isolated pay-per-request DynamoDB lifecycle mutex. Defaults to disabled."
}

resource "aws_dynamodb_table" "lifecycle_lock" {
  count                       = var.enable_lifecycle_lock ? 1 : 0
  name                        = "hms-dev-on-demand-lifecycle"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "LockName"
  deletion_protection_enabled = true

  attribute {
    name = "LockName"
    type = "S"
  }

  server_side_encryption {
    enabled = true
  }

  # No DynamoDB TTL: unexpected expiry or eventual TTL cleanup could allow
  # another actor to begin a second lifecycle job while an old one still runs.
  # A stranded lock must be independently investigated before manual release.
  lifecycle {
    prevent_destroy = true
  }

  tags = {
    Name    = "hms-dev-on-demand-lifecycle"
    Purpose = "exclusive-manual-lifecycle"
  }
}

output "lifecycle_lock_table_name" {
  description = "Null unless separately approved lock infrastructure is created."
  value       = var.enable_lifecycle_lock ? aws_dynamodb_table.lifecycle_lock[0].name : null
}
