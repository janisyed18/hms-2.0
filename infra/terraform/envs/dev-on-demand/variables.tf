variable "aws_region" {
  type        = string
  description = "On-demand Dev is limited to AWS Sydney."
  default     = "ap-southeast-2"
  validation {
    condition     = var.aws_region == "ap-southeast-2"
    error_message = "On-demand Dev is only approved in ap-southeast-2."
  }
}

variable "aws_profile" {
  type        = string
  description = "Local AWS CLI profile; GitHub Actions must override to empty and use OIDC."
  default     = "hf-dev"
}

variable "expected_account_id" {
  type        = string
  description = "Operator-verified 12-digit AWS account ID; no implicit account selection."
  validation {
    condition     = can(regex("^[0-9]{12}$", var.expected_account_id))
    error_message = "expected_account_id must be a 12-digit AWS account ID."
  }
}

variable "reviewed_ami_id" {
  type        = string
  description = "Explicitly reviewed x86_64 AL2023 AMI with SSM Agent; never auto-pick latest."
  validation {
    condition     = can(regex("^ami-[a-f0-9]{8,17}$", var.reviewed_ami_id))
    error_message = "Supply a reviewed AMI ID."
  }
}

variable "vpc_id" {
  type        = string
  description = "Existing HMS Dev VPC; no new NAT/VPC resources are created."
  validation {
    condition     = can(regex("^vpc-[a-f0-9]+$", var.vpc_id))
    error_message = "Supply an existing VPC ID."
  }
}

variable "public_subnet_id" {
  type        = string
  description = "Reviewed existing HMS public subnet in ap-southeast-2; no SSH ingress."
  validation {
    condition     = can(regex("^subnet-[a-f0-9]+$", var.public_subnet_id))
    error_message = "Supply a reviewed subnet ID."
  }
}

variable "instance_type" {
  type        = string
  default     = "t3a.large"
  description = "Initial 2vCPU/8GiB size; right-size only after signing and E2E load tests."
  validation {
    condition     = contains(["t3a.large", "t3a.medium"], var.instance_type)
    error_message = "Only reviewed, x86-compatible, cost-limited types are supported."
  }
}

variable "root_volume_gib" {
  type    = number
  default = 20
  validation {
    condition     = var.root_volume_gib >= 20 && var.root_volume_gib <= 80
    error_message = "Root volume must be 20-80 GiB."
  }
}

variable "data_volume_gib" {
  type    = number
  default = 40
  validation {
    condition     = var.data_volume_gib >= 40 && var.data_volume_gib <= 200
    error_message = "Data volume must be 40-200 GiB."
  }
}
