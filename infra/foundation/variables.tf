variable "kms_key_alias" {
  description = "Alias of the core-banking KMS key, without the alias/ prefix. Must equal FND-3's abc_bank_kms_key_alias, which the engineering role's access depends on."
  type        = string
  default     = "abc-bank-kms-key"
}

variable "kms_log_group_prefixes" {
  description = "CloudWatch Logs may use the key only for log groups whose names start with one of these prefixes."
  type        = list(string)
  default     = ["/aws/rds/", "/abc-bank/core-banking/"]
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
