# PHASE 1 FOUNDATION ONLY. No bootstrap, workload secrets, CloudFront switch,
# production data, automated start/stop, or AWS mutations are authorized by this PR.
# Never apply without the existing encrypted plan -> review -> apply controls.

data "aws_caller_identity" "current" {}

data "aws_subnet" "dev" {
  id = var.public_subnet_id
}

data "aws_ec2_managed_prefix_list" "cloudfront" {
  name = "com.amazonaws.global.cloudfront.origin-facing"
}

data "aws_ecr_repository" "backend" {
  name = "hms-dev-api"
}

data "aws_ecr_repository" "certificate_engine" {
  name = "hms-dev-certificate-engine"
}

locals {
  name = "hms-dev-on-demand"
}

resource "aws_security_group" "origin" {
  name_prefix = "hms-dev-on-demand-origin-"
  description = "Reserved HTTPS ingress from CloudFront only; no SSH or public API/db."
  vpc_id      = var.vpc_id

  ingress {
    description     = "CloudFront origin-facing HTTPS only (prefix-list quota weight applies)"
    from_port       = 443
    to_port         = 443
    protocol        = "tcp"
    prefix_list_ids = [data.aws_ec2_managed_prefix_list.cloudfront.id]
  }

  # Needed for SSM/ECR; narrow egress after the exact runtime dependencies
  # have been validated. Never open additional inbound ports.
  egress {
    description = "Outbound bootstrap/control plane access"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name = "hms-dev-on-demand-origin"
  }
}

resource "aws_iam_role" "instance" {
  name = "hms-dev-on-demand-instance"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Principal = {
        Service = "ec2.amazonaws.com"
      }
      Action = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.instance.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "pull_images_only" {
  name = "hms-dev-on-demand-ecr-pull-only"
  role = aws_iam_role.instance.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "EcrAuthorization"
        Effect   = "Allow"
        Action   = ["ecr:GetAuthorizationToken"]
        Resource = "*"
      },
      {
        Sid    = "PullOnlyApprovedHmsImages"
        Effect = "Allow"
        Action = [
          "ecr:BatchCheckLayerAvailability",
          "ecr:BatchGetImage",
          "ecr:GetDownloadUrlForLayer"
        ]
        Resource = [
          data.aws_ecr_repository.backend.arn,
          data.aws_ecr_repository.certificate_engine.arn
        ]
      },
      {
        # Host must not obtain either DEV signing key or root key by default.
        # Even a future broad grant cannot silently make this role a PKI provisioner.
        Sid      = "DenySigningAndOtherSecretValues"
        Effect   = "Deny"
        Action   = ["secretsmanager:GetSecretValue", "secretsmanager:BatchGetSecretValue"]
        Resource = "*"
      }
    ]
  })
}

resource "aws_iam_instance_profile" "instance" {
  name = "hms-dev-on-demand-instance"
  role = aws_iam_role.instance.name
}

resource "aws_instance" "dev" {
  ami                                  = var.reviewed_ami_id
  instance_type                        = var.instance_type
  subnet_id                            = var.public_subnet_id
  vpc_security_group_ids               = [aws_security_group.origin.id]
  iam_instance_profile                 = aws_iam_instance_profile.instance.name
  associate_public_ip_address          = false
  disable_api_termination              = true
  instance_initiated_shutdown_behavior = "stop"

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  credit_specification {
    cpu_credits = "standard"
  }

  root_block_device {
    encrypted             = true
    volume_type           = "gp3"
    volume_size           = var.root_volume_gib
    delete_on_termination = true
  }

  tags = {
    Name         = local.name
    Purpose      = "synthetic-dev-only"
    RuntimeState = "unconfigured"
  }

  lifecycle {
    prevent_destroy = true
    precondition {
      condition     = data.aws_caller_identity.current.account_id == var.expected_account_id
      error_message = "AWS account mismatch: refuse to create on-demand Dev instance."
    }
    precondition {
      condition     = data.aws_subnet.dev.vpc_id == var.vpc_id
      error_message = "Selected subnet does not belong to the reviewed VPC."
    }
  }
}

resource "aws_eip" "dev" {
  domain = "vpc"

  tags = {
    Name = "hms-dev-on-demand-origin"
  }
}

resource "aws_eip_association" "dev" {
  allocation_id = aws_eip.dev.id
  instance_id   = aws_instance.dev.id
}

# Separate data disk: EC2 replacement must not erase PostgreSQL/Redis Dev data.
# This is deliberately NOT formatted or mounted by Terraform/user_data.
resource "aws_ebs_volume" "data" {
  availability_zone = data.aws_subnet.dev.availability_zone
  size              = var.data_volume_gib
  type              = "gp3"
  encrypted         = true

  tags = {
    Name      = "hms-dev-on-demand-data"
    DataClass = "synthetic-only"
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_volume_attachment" "data" {
  device_name                    = "/dev/sdf"
  volume_id                      = aws_ebs_volume.data.id
  instance_id                    = aws_instance.dev.id
  stop_instance_before_detaching = true
}
