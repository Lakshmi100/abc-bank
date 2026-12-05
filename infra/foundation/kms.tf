# Customer-managed key for core-banking data (design 3.1 to 3.3).

# The policy names no IAM role: roles get access from their own IAM policies,
# through AccountIamPolicies. RDS, Secrets Manager and DMS need no statement
# here because they act for a principal in this account.
data "aws_iam_policy_document" "core_banking_key" {
  # AWS's standard statement. Without it the key could become unmanageable.
  statement {
    sid       = "AccountIamPolicies"
    effect    = "Allow"
    actions   = ["kms:*"]
    resources = ["*"]

    principals {
      type        = "AWS"
      identifiers = ["arn:${local.partition}:iam::${local.account_id}:root"]
    }
  }

  # CloudWatch Logs uses the key as itself, not for the caller.
  statement {
    sid    = "CloudWatchLogs"
    effect = "Allow"
    actions = [
      "kms:Encrypt",
      "kms:Decrypt",
      "kms:ReEncrypt*",
      "kms:GenerateDataKey*",
      "kms:Describe*",
    ]
    resources = ["*"]

    principals {
      type        = "Service"
      identifiers = ["logs.${local.region}.amazonaws.com"]
    }

    condition {
      test     = "ArnLike"
      variable = "kms:EncryptionContext:aws:logs:arn"
      values = [
        for prefix in var.kms_log_group_prefixes :
        "arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:${prefix}*"
      ]
    }
  }
}

resource "aws_kms_key" "core_banking" {
  description              = "ABC Bank core-banking data: RDS database, its secrets and exported logs, and DMS"
  key_usage                = "ENCRYPT_DECRYPT"
  customer_master_key_spec = "SYMMETRIC_DEFAULT"
  enable_key_rotation      = true
  rotation_period_in_days  = 365
  deletion_window_in_days  = 30
  policy                   = data.aws_iam_policy_document.core_banking_key.json

  lifecycle {
    prevent_destroy = true
  }
}

# FND-3 grants the engineering role access to the key by this alias. Without
# it, engineering loses access and the permissions boundary's deny stops matching.
resource "aws_kms_alias" "core_banking" {
  name          = "alias/${var.kms_key_alias}"
  target_key_id = aws_kms_key.core_banking.key_id

  lifecycle {
    prevent_destroy = true
  }
}
