# State bucket for every abc-bank Terraform root (design 3.3).
# Long-lived: never destroyed by a session.

data "aws_caller_identity" "current" {}

data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition

  sso_role_prefix = "arn:${local.partition}:iam::${local.account_id}:role/aws-reserved/sso.amazonaws.com/"

  # Only these principals may use the bucket; the policy denies everyone else.
  state_principal_arn_patterns = [
    "${local.sso_role_prefix}*AWSReservedSSO_${var.administrator_permission_set_name}_*",
    "${local.sso_role_prefix}*AWSReservedSSO_${var.engineering_permission_set_name}_*",
    "arn:${local.partition}:iam::${local.account_id}:role/${var.recovery_role_name}",
  ]
}

resource "aws_s3_bucket" "state" {
  bucket        = var.state_bucket_name
  force_destroy = false

  lifecycle {
    prevent_destroy = true
  }
}

# No lifecycle rule: every noncurrent version is kept, so state can be restored.
resource "aws_s3_bucket_versioning" "state" {
  bucket = aws_s3_bucket.state.id

  versioning_configuration {
    status = "Enabled"
  }
}

# SSE-S3. The switch to the customer-managed KMS key follows ABC-4.
resource "aws_s3_bucket_server_side_encryption_configuration" "state" {
  bucket = aws_s3_bucket.state.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "state" {
  bucket = aws_s3_bucket.state.id

  block_public_acls       = true
  ignore_public_acls      = true
  block_public_policy     = true
  restrict_public_buckets = true
}

# ACLs disabled: the account owns every object.
resource "aws_s3_bucket_ownership_controls" "state" {
  bucket = aws_s3_bucket.state.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

data "aws_iam_policy_document" "state" {
  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.state.arn,
      "${aws_s3_bucket.state.arn}/*",
    ]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }

  # Allowlist deny: no Allow statements. Access comes from the roles' identity
  # policies; this takes it away from every other principal, including bounded
  # /eng/ roles, roles at /, service-linked roles and the account root user.
  statement {
    sid     = "DenyAllButStatePrincipals"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.state.arn,
      "${aws_s3_bucket.state.arn}/*",
    ]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "ArnNotLike"
      variable = "aws:PrincipalArn"
      values   = local.state_principal_arn_patterns
    }
  }
}

resource "aws_s3_bucket_policy" "state" {
  bucket = aws_s3_bucket.state.id
  policy = data.aws_iam_policy_document.state.json

  depends_on = [aws_s3_bucket_public_access_block.state]
}
