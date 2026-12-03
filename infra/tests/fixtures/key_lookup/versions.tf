# Throwaway test root for ABC-4 (design 3.4). It stands in for a session root:
# it looks the key up by alias and creates nothing in AWS except its own state.
terraform {
  required_version = ">= 1.10, < 2.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}
