terraform {
  required_version = ">= 1.6.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region  = var.aws_region
  profile = var.aws_profile

  default_tags {
    tags = {
      Project       = "hms"
      Environment   = "dev-on-demand"
      ManagedBy     = "terraform"
      DataClass     = "synthetic-only"
    }
  }
}
