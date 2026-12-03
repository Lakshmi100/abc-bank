# Terraform and provider versions for the bootstrap root (design 3.1).
# 1.10 is the first Terraform version with S3-native state locking (use_lockfile).
terraform {
  required_version = ">= 1.10, < 2.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}
