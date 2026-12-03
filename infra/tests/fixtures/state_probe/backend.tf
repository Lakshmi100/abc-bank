# Partial backend (design 3.2, fixture exception): the test passes the key with
# -backend-config=key=tests/abc-3/<run-id>/terraform.tfstate so every run
# writes its own state object.
terraform {
  backend "s3" {
    bucket       = "abc-bank-offers-platform"
    region       = "us-east-1"
    use_lockfile = true
    encrypt      = true
  }
}
