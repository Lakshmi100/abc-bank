# Throwaway test root for ABC-3 (design 3.4). It has no AWS provider and no
# AWS resources: it exists only to write state into the state bucket.
terraform {
  required_version = ">= 1.10, < 2.0"
}
