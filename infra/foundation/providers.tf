# Credentials come from AWS_PROFILE (fnd-abc-bank-admin for this root); no profile here.
# Every taggable resource gets the four cost tags through default_tags.
provider "aws" {
  region = "us-east-1"

  default_tags {
    tags = var.cost_tags
  }
}
