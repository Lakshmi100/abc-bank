# Credentials come from AWS_PROFILE, set by the test; no profile here.
provider "aws" {
  region = "us-east-1"

  default_tags {
    tags = var.cost_tags
  }
}
