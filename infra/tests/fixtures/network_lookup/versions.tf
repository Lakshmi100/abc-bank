# Throwaway test root for ABC-5 (design 3.3). It stands in for a session root
# such as ABC-6's: it finds the network by tag and creates nothing in AWS
# except its own state.
terraform {
  required_version = ">= 1.10, < 2.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}
