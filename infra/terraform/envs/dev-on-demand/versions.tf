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
      # Must match existing Dev project tag for cross-stack cost attribution.
      # Do not diverge without a separately reviewed cost allocation strategy.
      Project     = "BAT HMS 2.0"
      Environment = "dev-on-demand"
      ManagedBy   = "terraform"
      DataClass   = "synthetic-only"
    }
  }
}
