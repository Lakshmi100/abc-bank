variable "state_bucket_name" {
  description = "Name of the S3 bucket that holds every abc-bank Terraform root's state. Must equal the backend bucket and FND-3's abc_bank_state_bucket grant."
  type        = string
  default     = "abc-bank-offers-platform"
}

variable "administrator_permission_set_name" {
  description = "IAM Identity Center permission set whose SSO role (AWSReservedSSO_<name>_*) the bucket policy lets in."
  type        = string
  default     = "Administrator"
}

variable "engineering_permission_set_name" {
  description = "IAM Identity Center permission set for engineers whose SSO role (AWSReservedSSO_<name>_*) the bucket policy lets in."
  type        = string
  default     = "ABCBankEngineering"
}

variable "recovery_role_name" {
  description = "Organization recovery role (path /) the bucket policy lets in."
  type        = string
  default     = "OrganizationAccountAccessRole"
}

variable "cost_tags" {
  description = "The four cost tags applied to every taggable resource through the provider's default_tags."
  type        = map(string)
  default = {
    data-product = "abc-bank"
    environment  = "dev"
    owner        = "Lakshmi100"
    cost-center  = "offers-platform-portfolio"
  }
}
