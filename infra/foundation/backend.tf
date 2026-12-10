# State lives in the bucket that infra/bootstrap/ creates.
terraform {
  backend "s3" {
    bucket       = "abc-bank-offers-platform"
    key          = "foundation/terraform.tfstate"
    region       = "us-east-1"
    use_lockfile = true
    encrypt      = true
  }
}
