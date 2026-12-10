output "kms_key_arn" {
  description = "ARN of the core-banking KMS key."
  value       = aws_kms_key.core_banking.arn
}

output "kms_key_alias" {
  description = "Alias of the core-banking KMS key, with the alias/ prefix; other roots look the key up by it."
  value       = aws_kms_alias.core_banking.name
}
