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

variable "vpc_name" {
  description = "Name tag of the private VPC, and the prefix of its other resources' Name tags. Other roots find the VPC by this Name tag."
  type        = string
  default     = "abc-bank"
}

variable "vpc_cidr" {
  description = "IPv4 range of the private VPC. Ranges not used by private_subnet_cidrs are free for later subnets."
  type        = string
  default     = "10.20.0.0/16"
}

variable "private_subnet_cidrs" {
  description = "Private subnets: Availability Zone ID (not name, so the choice is the same in every account) to IPv4 range inside vpc_cidr. A /24 leaves 251 usable addresses."
  type        = map(string)
  default = {
    "use1-az1" = "10.20.0.0/24"
    "use1-az2" = "10.20.1.0/24"
  }
}
