# State for this root lives in the bucket the root creates (design 3.2).
# The first run in an empty account uses local state and then migrates it
# here; see infra/README.md "Bootstrap from an empty account".
terraform {
  backend "s3" {
    bucket       = "abc-bank-offers-platform"
    key          = "bootstrap/terraform.tfstate"
    region       = "us-east-1"
    use_lockfile = true
    encrypt      = true
  }
}
