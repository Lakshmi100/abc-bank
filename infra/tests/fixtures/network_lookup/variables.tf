variable "vpc_name" {
  description = "Name tag of the VPC to look up. The test overrides it to check that a wrong name fails."
  type        = string
  default     = "abc-bank"
}

variable "private_subnet_tier" {
  description = "Value of the tier tag that marks the private subnets. The test overrides it to check that a lookup finding no subnets fails."
  type        = string
  default     = "private"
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
