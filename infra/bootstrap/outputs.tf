output "state_bucket_name" {
  description = "Name of the Terraform state bucket; use it as the backend bucket in every root."
  value       = aws_s3_bucket.state.id
}

output "state_bucket_arn" {
  description = "ARN of the Terraform state bucket."
  value       = aws_s3_bucket.state.arn
}
