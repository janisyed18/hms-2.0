# Optional power-on identity. No privileges to stop, terminate, deploy or
# modify AWS infrastructure. Disabled until the reviewed plan and GitHub
# environment protection are in place. The host remains "unconfigured".
variable "enable_runtime_start_role" {
  type        = bool
  default     = false
  description = "Create a minimal GitHub OIDC role for manually powering on the approved Dev host. Defaults to off."
}

data "aws_iam_openid_connect_provider" "github_actions" {
  url = "https://token.actions.githubusercontent.com"
}

resource "aws_iam_role" "runtime_start" {
  count = var.enable_runtime_start_role ? 1 : 0
  name  = "hms-dev-on-demand-start"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Principal = {
        Federated = data.aws_iam_openid_connect_provider.github_actions.arn
      }
      Action = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
          "token.actions.githubusercontent.com:sub" = "repo:janisyed18/hms-2.0:environment:aws-dev-on-demand"
        }
      }
    }]
  })
}

resource "aws_iam_role_policy" "runtime_start" {
  count = var.enable_runtime_start_role ? 1 : 0
  name  = "hms-dev-on-demand-start-only"
  role  = aws_iam_role.runtime_start[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "InspectInstanceState"
        Effect   = "Allow"
        Action   = ["ec2:DescribeInstances", "ec2:DescribeInstanceStatus", "ec2:DescribeTags"]
        Resource = "*"
      },
      {
        Sid      = "PowerOnOnlyPreparedInstance"
        Effect   = "Allow"
        Action   = ["ec2:StartInstances"]
        Resource = aws_instance.dev.arn
        Condition = {
          StringEquals = {
            "ec2:ResourceTag/RuntimeState" = "ready"
            "ec2:ResourceTag/Purpose"      = "synthetic-dev-only"
            "ec2:ResourceTag/ManagedBy"    = "terraform"
          }
        }
      }
    ]
  })
}
