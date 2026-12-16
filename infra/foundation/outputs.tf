output "kms_key_arn" {
  description = "ARN of the core-banking KMS key."
  value       = aws_kms_key.core_banking.arn
}

output "kms_key_alias" {
  description = "Alias of the core-banking KMS key, with the alias/ prefix; other roots look the key up by it."
  value       = aws_kms_alias.core_banking.name
}

output "vpc_id" {
  description = "ID of the private VPC. Other roots look it up by its Name tag, not by this ID."
  value       = aws_vpc.main.id
}

output "private_subnet_ids" {
  description = "IDs of the private subnets, by Availability Zone ID. Other roots look them up by the tag tier = private."
  value       = { for zone_id, subnet in aws_subnet.private : zone_id => subnet.id }
}

output "s3_endpoint_id" {
  description = "ID of the S3 gateway endpoint on the private route table."
  value       = aws_vpc_endpoint.s3.id
}
