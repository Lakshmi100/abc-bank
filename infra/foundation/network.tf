# Private network for the ABC Bank account (ABC-5, design 3.1 to 3.3).
#
# One VPC with two private subnets in two Availability Zones and no way out
# to the internet: no internet, NAT or egress-only gateway, no public subnet,
# no Elastic IP. S3 is reached through a gateway endpoint, limited to the
# organization's buckets and a named list of AWS-owned buckets.
#
# Each resource's own tags hold only Name (and tier on subnets); the four cost
# tags come from the provider's default_tags. Other roots find the network by
# these tags, never by ID (infra/README.md, section 9).

# Gives the organization ID for the endpoint policy. A literal ID, unlike the
# caller's-organization policy variable, can't be matched by a principal from
# another organization using its own buckets (design D4).
data "aws_organizations_organization" "current" {}

locals {
  # AWS-owned buckets in us-east-1 that instances here may read from. Kept in
  # code, not a variable, so the list can't be widened without a code change.
  # Each name was checked against the cited AWS page on 2026-12-10.
  aws_owned_buckets = [
    # Amazon Linux 2023 package repositories (dnf). Amazon Linux 2023 User
    # Guide, Kernel Live Patching, "Policy requirements":
    # https://docs.aws.amazon.com/linux/al2023/ug/live-patching.html
    # "arn:aws:s3:::al2023-repos-region-de612dc2/*", "Amazon S3 bucket
    # containing AL2023 repositories". The repository page shows the same
    # bucket in its mirror URLs:
    # https://docs.aws.amazon.com/linux/al2023/ug/managing-repos-os-updates.html
    "al2023-repos-us-east-1-de612dc2",

    # SSM Agent install and update files. Systems Manager User Guide, SSM
    # Agent technical details, "Required bucket permissions":
    # https://docs.aws.amazon.com/systems-manager/latest/userguide/ssm-agent-technical-details.html
    # "arn:aws:s3:::amazon-ssm-region/*", "Required for updating SSM Agent
    # installations".
    "amazon-ssm-us-east-1",

    # Modules used by SSM documents, including AWS-UpdateSSMAgent. Same SSM
    # page and table:
    # https://docs.aws.amazon.com/systems-manager/latest/userguide/ssm-agent-technical-details.html
    # "arn:aws:s3:::aws-ssm-region/*", "modules required for use with Systems
    # Manager documents".
    "aws-ssm-us-east-1",
  ]
}

resource "aws_vpc" "main" {
  cidr_block = var.vpc_cidr

  # RDS and interface endpoints (ABC-6) need both.
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = {
    Name = var.vpc_name
  }
}

# Keyed by Availability Zone ID, not name, so the choice is the same in every
# account.
resource "aws_subnet" "private" {
  for_each = var.private_subnet_cidrs

  vpc_id                          = aws_vpc.main.id
  availability_zone_id            = each.key
  cidr_block                      = each.value
  map_public_ip_on_launch         = false
  assign_ipv6_address_on_creation = false

  tags = {
    Name = "${var.vpc_name}-private-${each.key}"
    tier = "private"
  }
}

# Only the implicit local route; the S3 endpoint adds its own.
resource "aws_route_table" "private" {
  vpc_id = aws_vpc.main.id

  tags = {
    Name = "${var.vpc_name}-private"
  }
}

resource "aws_route_table_association" "private" {
  for_each = aws_subnet.private

  subnet_id      = each.value.id
  route_table_id = aws_route_table.private.id
}

# Adopted so it is tagged and holds no routes. No subnet uses it.
resource "aws_default_route_table" "main" {
  default_route_table_id = aws_vpc.main.default_route_table_id
  route                  = []

  tags = {
    Name = "${var.vpc_name}-main-unused"
  }
}

# Adopting the default security group with no ingress or egress blocks
# removes every rule from it.
resource "aws_default_security_group" "default" {
  vpc_id = aws_vpc.main.id

  tags = {
    Name = "${var.vpc_name}-default-no-rules"
  }
}

# Adopted only so it is tagged (design D5). The rules restate AWS's own
# defaults; without them, adoption would block all traffic.
resource "aws_default_network_acl" "default" {
  default_network_acl_id = aws_vpc.main.default_network_acl_id
  subnet_ids             = [for subnet in aws_subnet.private : subnet.id]

  ingress {
    rule_no    = 100
    action     = "allow"
    protocol   = "-1"
    cidr_block = "0.0.0.0/0"
    from_port  = 0
    to_port    = 0
  }

  egress {
    rule_no    = 100
    action     = "allow"
    protocol   = "-1"
    cidr_block = "0.0.0.0/0"
    from_port  = 0
    to_port    = 0
  }

  tags = {
    Name = "${var.vpc_name}-default"
  }
}

# Exactly two statements (design 3.2). Requests that name no bucket carry no
# aws:ResourceOrgID and match neither, so the endpoint denies them.
data "aws_iam_policy_document" "s3_endpoint" {
  statement {
    sid       = "OrganizationBuckets"
    effect    = "Allow"
    actions   = ["s3:*"]
    resources = ["*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:ResourceOrgID"
      values   = [data.aws_organizations_organization.current.id]
    }
  }

  # dnf repository reads are anonymous, so no principal condition can apply.
  statement {
    sid     = "AwsOwnedBuckets"
    effect  = "Allow"
    actions = ["s3:GetObject"]
    resources = [
      for bucket in local.aws_owned_buckets :
      "arn:${local.partition}:s3:::${bucket}/*"
    ]

    principals {
      type        = "*"
      identifiers = ["*"]
    }
  }
}

resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.main.id
  service_name      = "com.amazonaws.${local.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.private.id]
  policy            = data.aws_iam_policy_document.s3_endpoint.json

  tags = {
    Name = "${var.vpc_name}-s3"
  }
}

# The default VPC is deleted once with infra/scripts/delete_default_vpc.py.
# Every later plan warns if one comes back.
# The lookup is top level: a data source nested in a check is deferred to apply, so no-change plans would exit 2.
data "aws_vpcs" "default" {
  filter {
    name   = "is-default"
    values = ["true"]
  }
}

check "no_default_vpc" {
  assert {
    condition     = length(data.aws_vpcs.default.ids) == 0
    error_message = "The account has a default VPC in ${local.region} again. Run infra/scripts/delete_default_vpc.py (infra/README.md, section 9)."
  }
}
