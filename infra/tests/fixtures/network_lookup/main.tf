# The lookup ABC-6 and later roots copy (design 3.3). Both data sources call
# only ec2:Describe*, which the engineering role has.
data "aws_vpc" "core_banking" {
  tags = {
    Name = var.vpc_name
  }
}

data "aws_subnets" "private" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.core_banking.id]
  }

  tags = {
    tier = var.private_subnet_tier
  }

  # aws_subnets returns an empty list when nothing matches, so a wrong tag
  # would plan cleanly. RDS needs subnets in two Availability Zones.
  lifecycle {
    postcondition {
      condition     = length(self.ids) >= 2
      error_message = "The private subnet lookup found fewer than two subnets tagged tier = ${var.private_subnet_tier} in VPC ${var.vpc_name}."
    }
  }
}

# terraform_data is built into Terraform: it creates nothing in AWS.
resource "terraform_data" "network" {
  input = {
    vpc_id             = data.aws_vpc.core_banking.id
    private_subnet_ids = sort(data.aws_subnets.private.ids)
  }
}

output "vpc_id" {
  description = "ID of the VPC the Name tag lookup found."
  value       = data.aws_vpc.core_banking.id
}

output "private_subnet_ids" {
  description = "IDs of the private subnets the tier tag lookup found, sorted."
  value       = sort(data.aws_subnets.private.ids)
}
