# Calls only kms:DescribeKey, so it works as the engineering role. The
# aws_kms_alias data source would need kms:ListAliases, which that role lacks.
data "aws_kms_key" "core_banking" {
  key_id = "alias/${var.kms_key_alias}"
}

# terraform_data is built into Terraform: it creates nothing in AWS.
resource "terraform_data" "key_arn" {
  input = data.aws_kms_key.core_banking.arn
}

output "kms_key_arn" {
  description = "ARN of the key the alias points to."
  value       = data.aws_kms_key.core_banking.arn
}
