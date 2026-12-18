variable "aws_region" {
  description = "AWS region for the dev environment."
  type        = string
  default     = "ap-southeast-2"
}

variable "aws_profile" {
  description = "Local AWS CLI profile used for Terraform runs. GitHub Actions uses OIDC instead."
  type        = string
  default     = "hf-dev"
}

variable "project" {
  description = "Short project name used in AWS resource names."
  type        = string
  default     = "hms"
}

variable "environment" {
  description = "Deployment environment name."
  type        = string
  default     = "dev"
}

variable "github_repository" {
  description = "GitHub repository allowed to assume the deployment role."
  type        = string
  default     = "janisyed18/hms-2.0"
}

variable "github_deploy_refs" {
  description = "GitHub OIDC subject claims allowed to deploy this environment."
  type        = list(string)
  default = [
    "repo:janisyed18/hms-2.0:environment:aws-dev",
    "repo:janisyed18/hms-2.0:ref:refs/heads/main",
  ]
}

variable "vpc_cidr" {
  description = "CIDR block for the dev VPC."
  type        = string
  default     = "10.42.0.0/16"
}

variable "public_subnet_cidrs" {
  description = "Public subnet CIDRs. ECS dev tasks run here with public egress."
  type        = list(string)
  default     = ["10.42.0.0/24", "10.42.1.0/24"]
}

variable "private_subnet_cidrs" {
  description = "Private subnet CIDRs for RDS and ElastiCache."
  type        = list(string)
  default     = ["10.42.10.0/24", "10.42.11.0/24"]
}

variable "db_name" {
  description = "PostgreSQL database name."
  type        = string
  default     = "hms"
}

variable "db_username" {
  description = "PostgreSQL master username."
  type        = string
  default     = "hms"
}

variable "db_instance_class" {
  description = "RDS instance class for dev."
  type        = string
  default     = "db.t4g.micro"
}

variable "db_allocated_storage_gb" {
  description = "Allocated RDS storage in GB."
  type        = number
  default     = 20
}

variable "log_retention_days" {
  description = "CloudWatch retention for all dev ECS log groups. The API group also receives migrate-task output, which can include development account emails, so keep this short."
  type        = number
  default     = 14

  validation {
    condition = contains(
      [1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365],
      var.log_retention_days
    )
    error_message = "log_retention_days must be a retention value CloudWatch Logs supports (1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180 or 365)."
  }
}

variable "redis_node_type" {
  description = "ElastiCache Redis node type for dev."
  type        = string
  default     = "cache.t4g.micro"
}

variable "api_desired_count" {
  description = "Desired count for the API ECS service."
  type        = number
  default     = 1
}

variable "worker_desired_count" {
  description = "Desired count for the Celery worker ECS service. Zero keeps dev core records online without background delivery."
  type        = number
  default     = 1
}

variable "beat_desired_count" {
  description = "Desired count for the Celery beat ECS service. Zero pauses scheduled dev jobs."
  type        = number
  default     = 1
}

variable "certificate_engine_desired_count" {
  description = "Desired count for the certificate engine ECS service. Certificate issuance needs the engine running; zero pauses certificate rendering and signing in dev. The engine validates its signing material at startup and exits if it is wrong, so raise this only once the signing PKI is provisioned and the hardened engine image is in ECR."
  type        = number
  default     = 1
}

variable "pki_enabled" {
  description = "Inject the signing-PKI trust anchor into backend tasks. The DEV signing PKI secrets have been provisioned (docs/aws/dev-signing-pki.md), so this is true; a new environment must provision them first because ECS cannot start a task whose secret has no value."
  type        = bool
  default     = true
}

variable "pki_provisioner_principal_arns" {
  description = "IAM principals allowed (with MFA) to assume the PKI provisioner role that can write the signing PKI secrets, including the root CA key. Empty creates no role; provisioning then uses an administrator session."
  type        = list(string)
  default     = []
}

variable "image_tag" {
  description = "Container image tag used by ECS task definitions. CI pushes latest and forces new deployments."
  type        = string
  default     = "latest"
}

variable "auth_mfa_key_version" {
  description = "Current version used to encrypt new TOTP secrets. Retain older keys in the app secret during rotation."
  type        = number
  default     = 1

  validation {
    condition     = var.auth_mfa_key_version >= 1 && floor(var.auth_mfa_key_version) == var.auth_mfa_key_version
    error_message = "auth_mfa_key_version must be a positive integer."
  }
}

variable "history_retention_mode" {
  description = "S3 Object Lock default retention mode for archived deleted-customer evidence. GOVERNANCE lets an administrator with s3:BypassGovernanceRetention shorten or remove retention, which suits a development account. COMPLIANCE cannot be shortened or removed by anyone, including the account root, until the period ends, so use it only once the retention period is approved."
  type        = string
  default     = "GOVERNANCE"

  validation {
    condition     = contains(["GOVERNANCE", "COMPLIANCE"], var.history_retention_mode)
    error_message = "history_retention_mode must be GOVERNANCE or COMPLIANCE."
  }
}

variable "history_retention_days" {
  description = "Default Object Lock retention, in days, for archived deleted-customer evidence. DEV holds synthetic data only, so it defaults to 30 days with GOVERNANCE. Set exactly one of history_retention_days and history_retention_years; the backend refuses to delete customers while the bucket's retention is shorter than its own setting, which this passes to it as HISTORY_RETENTION_DAYS."
  type        = number
  default     = 30

  validation {
    condition     = var.history_retention_days >= 0 && floor(var.history_retention_days) == var.history_retention_days
    error_message = "history_retention_days must be a whole number of days."
  }
}

variable "history_retention_years" {
  description = "Alternative to history_retention_days, in whole years (365 days each for the backend's check). Leave at 0 when using days. Production needs a period approved by the business and legal; none is approved yet."
  type        = number
  default     = 0

  validation {
    condition     = var.history_retention_years >= 0 && floor(var.history_retention_years) == var.history_retention_years
    error_message = "history_retention_years must be a whole number of years."
  }

  validation {
    condition     = (var.history_retention_years > 0) != (var.history_retention_days > 0)
    error_message = "Set exactly one of history_retention_days and history_retention_years."
  }
}

variable "history_retention_approval" {
  description = "Reference (ticket or decision record) approving this environment's evidence retention period. DEV: the recorded 2026-11-11 approval (see docs/design/customer-deletion-approvals.md). The backend keeps customer deletion unavailable outside local/test while this is empty."
  type        = string
  default     = "https://github.com/janisyed18/hms-2.0/issues/125#issuecomment-6787691378"
}

variable "customer_deletion_enabled" {
  description = "Turn on customer deletion with preserved history in the backend. DEV only: enabled by the reviewed change that records the approval. Also needs history_retention_approval; production must not reuse this."
  type        = bool
  default     = true
}

variable "enable_deletion_protection" {
  description = "Enable deletion protection for stateful resources."
  type        = bool
  default     = false
}

variable "enable_waf" {
  description = "Attach AWS WAF managed rules and request-rate limiting to the public ALB. This incurs AWS WAF charges."
  type        = bool
  default     = false
}

variable "public_root_domain" {
  description = "Verified public DNS suffix for HMS, for example example.com. Leave empty to retain the development CloudFront URLs."
  type        = string
  default     = ""

  validation {
    condition     = var.public_root_domain == "" || can(regex("^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$", var.public_root_domain))
    error_message = "public_root_domain must be a lowercase DNS name without a scheme or path."
  }
}

variable "staff_hostname" {
  description = "Public staff application hostname served by CloudFront, for example hms.example.com. Leave empty with the other domain settings to retain development URLs."
  type        = string
  default     = ""

  validation {
    condition     = var.staff_hostname == "" || can(regex("^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$", var.staff_hostname))
    error_message = "staff_hostname must be a lowercase DNS name without a scheme or path."
  }
}

variable "api_origin_hostname" {
  description = "Dedicated public DNS hostname that CloudFront uses as the ALB HTTPS origin, for example api-origin.example.com. Direct API requests are rejected by the origin-secret guard."
  type        = string
  default     = ""

  validation {
    condition     = var.api_origin_hostname == "" || can(regex("^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$", var.api_origin_hostname))
    error_message = "api_origin_hostname must be a lowercase DNS name without a scheme or path."
  }
}

variable "public_hosted_zone_id" {
  description = "Public Route 53 hosted zone ID used for the staff CloudFront and API-origin ALB alias records. Leave empty with the other domain settings to retain development URLs."
  type        = string
  default     = ""

  validation {
    condition     = var.public_hosted_zone_id == "" || can(regex("^Z[A-Z0-9]+$", var.public_hosted_zone_id))
    error_message = "public_hosted_zone_id must be a Route 53 hosted zone ID such as Z0123456789ABCDEF."
  }
}

variable "alb_acm_certificate_arn" {
  description = "Issued ACM certificate ARN in ap-southeast-2 covering api_origin_hostname. Leave empty with the other domain settings to retain development URLs."
  type        = string
  default     = ""

  validation {
    condition     = var.alb_acm_certificate_arn == "" || can(regex("^arn:aws:acm:ap-southeast-2:[0-9]{12}:certificate/[0-9a-f-]+$", var.alb_acm_certificate_arn))
    error_message = "alb_acm_certificate_arn must be an ACM certificate ARN from ap-southeast-2."
  }
}

variable "cloudfront_acm_certificate_arn" {
  description = "Issued ACM certificate ARN in us-east-1 covering staff_hostname. Leave empty with the other domain settings to retain development URLs."
  type        = string
  default     = ""

  validation {
    condition     = var.cloudfront_acm_certificate_arn == "" || can(regex("^arn:aws:acm:us-east-1:[0-9]{12}:certificate/[0-9a-f-]+$", var.cloudfront_acm_certificate_arn))
    error_message = "cloudfront_acm_certificate_arn must be an ACM certificate ARN from us-east-1."
  }
}

variable "waf_rate_limit" {
  description = "Maximum requests per source IP in a rolling five-minute period before AWS WAF blocks it."
  type        = number
  default     = 2000

  validation {
    condition     = var.waf_rate_limit >= 100
    error_message = "waf_rate_limit must be at least 100 requests per five minutes."
  }
}

variable "notification_channel_mode" {
  description = "Notification delivery mode for ECS tasks. Use live only after SES/Twilio secrets are populated."
  type        = string
  default     = "console"

  validation {
    condition     = contains(["console", "live"], var.notification_channel_mode)
    error_message = "notification_channel_mode must be console or live."
  }
}

variable "notification_sender_name" {
  description = "Display name used in outbound notification emails."
  type        = string
  default     = "BAT Engineering"
}

variable "notification_email_provider" {
  description = "Live email provider. AWS dev uses aws_ses so ECS task role credentials are used instead of SMTP secrets."
  type        = string
  default     = "aws_ses"

  validation {
    condition     = contains(["smtp", "aws_ses"], var.notification_email_provider)
    error_message = "notification_email_provider must be smtp or aws_ses."
  }
}

variable "notification_smtp_host" {
  description = "SMTP hostname used for live email notifications."
  type        = string
  default     = "email-smtp.ap-southeast-2.amazonaws.com"
}

variable "notification_smtp_port" {
  description = "SMTP port used for live email notifications."
  type        = number
  default     = 587
}

variable "notification_smtp_use_tls" {
  description = "Whether the SMTP adapter should negotiate STARTTLS."
  type        = bool
  default     = true
}

variable "notification_email_from_address" {
  description = "Verified SES email identity used as the From address."
  type        = string
  default     = "no-reply@hftechnologies.com.au"
}

variable "notification_ses_region" {
  description = "AWS region used by the SES API adapter. Defaults to aws_region."
  type        = string
  default     = ""
}

variable "notification_ses_configuration_set_name" {
  description = "Optional existing SES configuration set name. Defaults to hms-dev-notifications."
  type        = string
  default     = ""
}

variable "notification_create_ses_email_identity" {
  description = "Create an SES email identity for notification_email_from_address. Verification email approval is still manual."
  type        = bool
  default     = true
}

variable "notification_smtp_username" {
  description = "Initial SES SMTP username stored in Secrets Manager. Prefer updating the created secret directly for rotations."
  type        = string
  default     = ""
  sensitive   = true
}

variable "notification_smtp_password" {
  description = "Initial SES SMTP password stored in Secrets Manager. Prefer updating the created secret directly for rotations."
  type        = string
  default     = ""
  sensitive   = true
}

variable "notification_twilio_account_sid" {
  description = "Initial Twilio Account SID stored in Secrets Manager."
  type        = string
  default     = ""
  sensitive   = true
}

variable "notification_twilio_auth_token" {
  description = "Initial Twilio Auth Token stored in Secrets Manager."
  type        = string
  default     = ""
  sensitive   = true
}

variable "notification_twilio_from" {
  description = "Initial Twilio sender, E.164 number or alphanumeric sender ID, stored in Secrets Manager."
  type        = string
  default     = ""
  sensitive   = true
}

variable "notification_twilio_status_callback_url" {
  description = "Exact public HTTPS URL configured in Twilio for signed status callbacks. Leave empty until an HTTPS custom domain is available."
  type        = string
  default     = ""
}

# Opt-in only: approved on-demand Dev EC2 -> existing isolated Fargate signer.
# Leave empty until the new host's SG and all certificate tests have passed.
variable "on_demand_origin_security_group_id" {
  description = "Approved on-demand Dev EC2 security-group ID permitted to call the ECS certificate engine on gRPC/50051; empty disables."
  type        = string
  default     = ""

  validation {
    condition     = var.on_demand_origin_security_group_id == "" || can(regex("^sg-[a-f0-9]+$", var.on_demand_origin_security_group_id))
    error_message = "Set an approved AWS security-group ID or leave empty to disable."
  }
}
