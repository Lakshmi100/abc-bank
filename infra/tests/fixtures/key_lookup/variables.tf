variable "kms_key_alias" {
  description = "Alias of the key to look up, without the alias/ prefix. The test overrides it to check that a wrong alias fails."
  type        = string
  default     = "abc-bank-kms-key"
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
