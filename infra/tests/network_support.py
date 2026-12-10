"""Shared constants and helpers for the ABC-5 (private network) tests.

Holds the values the design fixes (names, tags, CIDRs, the three AWS-owned
buckets), readers for the foundation root's network code, the endpoint-policy
checks used both offline and live, and the real-AWS helpers: network lookups,
snapshots, and the short-lived things the tests create (subnet groups and the
Lambda probe).

Nothing here runs on import. No function changes or deletes the VPC, its
subnets, route tables, network ACL, default security group or S3 endpoint, or
the ABC-4 KMS key or alias, and none creates or deletes a default VPC.
"""

import io
import ipaddress
import json
import re
import shutil
import time
import zipfile
from pathlib import Path

from aws_support import new_run_id
from botocore.config import Config
from infra_support import (
    COST_TAGS,
    FOUNDATION_DIR,
    REGION,
    STATE_BUCKET,
    describe_result,
    load_root,
    root_named_blocks,
    root_resources,
    run_terraform,
)
from kms_support import KEY_ALIAS, resolve_variables

# --- Values the design fixes (design 3.1 to 3.3) -----------------------------

VPC_NAME = "abc-bank"
VPC_CIDR = "10.20.0.0/16"
PRIVATE_SUBNET_CIDRS = {"use1-az1": "10.20.0.0/24", "use1-az2": "10.20.1.0/24"}
PRIVATE_TIER_TAG_KEY = "tier"
PRIVATE_TIER_TAG_VALUE = "private"
NETWORK_FILE = FOUNDATION_DIR / "network.tf"
FOUNDATION_STATE_KEY = "foundation/terraform.tfstate"
NETWORK_LOOKUP_STATE_PREFIX = "tests/abc-5/"
LOOKUP_RESOURCE_ADDRESS = "terraform_data.network"

# Everything the tests create that has a free name starts with this.
TEST_NAME_PREFIX = "abc-5-"

MIN_FREE_ADDRESSES = 200
# AWS keeps the first four addresses and the last one of every subnet.
AWS_RESERVED_ADDRESSES_PER_SUBNET = 5

S3_SERVICE_NAME = f"com.amazonaws.{REGION}.s3"
ORGANIZATION_STATEMENT_SID = "OrganizationBuckets"
AWS_OWNED_STATEMENT_SID = "AwsOwnedBuckets"
ORGANIZATION_CONDITION_KEY = "aws:ResourceOrgID"

# Design 3.2 and design-feedback.md Q1, each with the page it comes from.
AWS_OWNED_BUCKET_SOURCES = {
    "al2023-repos-us-east-1-de612dc2": (
        "https://docs.aws.amazon.com/linux/al2023/ug/live-patching.html"
    ),
    "amazon-ssm-us-east-1": (
        "https://docs.aws.amazon.com/systems-manager/latest/userguide/"
        "ssm-agent-technical-details.html"
    ),
    "aws-ssm-us-east-1": (
        "https://docs.aws.amazon.com/systems-manager/latest/userguide/"
        "ssm-agent-technical-details.html"
    ),
}
AWS_OWNED_BUCKETS = sorted(AWS_OWNED_BUCKET_SOURCES)
AWS_OWNED_ACTIONS = ["s3:GetObject"]

# Amazon Linux 2 repository buckets (story R2 excludes them).
AMAZON_LINUX_2_BUCKET_PATTERN = re.compile(r"^amazonlinux(\.|-2-repos-)")
# A region name inside a bucket name, such as us-east-1 or ap-southeast-2.
REGION_IN_NAME_PATTERN = re.compile(r"(?<![a-z])[a-z]{2}-[a-z]+-[0-9]+")

# Resource types that only the long-lived network root may declare (TC43).
NETWORK_RESOURCE_TYPES = [
    "aws_vpc",
    "aws_subnet",
    "aws_route_table",
    "aws_vpc_endpoint",
]

# Ways out of the VPC, and resources billed by the hour (TC08).
FORBIDDEN_NETWORK_RESOURCE_TYPES = [
    "aws_nat_gateway",
    "aws_internet_gateway",
    "aws_internet_gateway_attachment",
    "aws_egress_only_internet_gateway",
    "aws_eip",
    "aws_eip_association",
    "aws_vpn_gateway",
    "aws_vpn_gateway_attachment",
    "aws_ec2_transit_gateway_vpc_attachment",
    "aws_vpc_peering_connection",
]
OPEN_DESTINATIONS = ["0.0.0.0/0", "::/0"]

# Route targets that lead out of the VPC (TC05).
FORBIDDEN_ROUTE_TARGETS = [
    "EgressOnlyInternetGatewayId",
    "NatGatewayId",
    "InstanceId",
    "TransitGatewayId",
    "VpcPeeringConnectionId",
    "CarrierGatewayId",
    "LocalGatewayId",
    "CoreNetworkArn",
]

# Resource types in the foundation state that are not billed by the hour (TC34).
# The KMS key and alias are ABC-4's; the key is billed monthly, not hourly.
STATE_TYPES_NOT_BILLED_BY_THE_HOUR = [
    "aws_vpc",
    "aws_subnet",
    "aws_route_table",
    "aws_route",
    "aws_route_table_association",
    "aws_default_route_table",
    "aws_default_security_group",
    "aws_default_network_acl",
    "aws_vpc_endpoint",
    "aws_vpc_endpoint_route_table_association",
    "aws_kms_key",
    "aws_kms_alias",
]

# Condition operators that also pass when the key is missing from the request.
MISSING_KEY_OPERATOR_MARKERS = ["IfExists", "ForAllValues:", "Null"]

PROBE_WAIT_SECONDS = 600
# Lambda can take a long time to release a deleted function's network interfaces.
INTERFACE_RELEASE_SECONDS = 2700
TAGGING_API_WAIT_SECONDS = 120


# --- Offline: the foundation root's code --------------------------------------


def foundation_declares_the_vpc() -> bool:
    """Say whether infra/foundation/ declares an aws_vpc resource."""
    if not FOUNDATION_DIR.is_dir():
        return False
    for resource in root_resources(load_root(FOUNDATION_DIR)):
        resource_type = resource[0]
        if resource_type == "aws_vpc":
            return True
    return False


def require_network_root() -> None:
    """Fail clearly when the network has not been written yet.

    A scan that finds nothing forbidden proves nothing while there is no
    network to scan, so the negative scans call this first.
    """
    assert NETWORK_FILE.is_file(), f"{NETWORK_FILE} does not exist"
    assert foundation_declares_the_vpc(), "infra/foundation declares no aws_vpc"


def foundation_variables() -> dict[str, dict]:
    """Return the foundation root's variables, name to body."""
    return root_named_blocks(load_root(FOUNDATION_DIR), "variable")


def network_resource(resource_type: str, resource_name: str) -> dict:
    """Return one foundation resource with whole-value variable defaults filled in."""
    require_network_root()
    foundation = load_root(FOUNDATION_DIR)
    variables = root_named_blocks(foundation, "variable")
    for found_type, found_name, body in root_resources(foundation):
        if found_type == resource_type and found_name == resource_name:
            resolved = {}
            for argument, value in body.items():
                resolved[argument] = resolve_variables(value, variables)
            return resolved
    raise AssertionError(f"infra/foundation has no {resource_type}.{resource_name}")


def usable_addresses(cidr: str) -> int:
    """Return how many addresses AWS leaves free in a new subnet of this CIDR."""
    network = ipaddress.ip_network(cidr)
    return network.num_addresses - AWS_RESERVED_ADDRESSES_PER_SUBNET


def every_data_source(root_config: dict[str, list]) -> list[tuple[str, str]]:
    """Return (type, name) of every data source, including those inside check blocks."""
    found = []
    blocks = list(root_config.get("data", []))
    for check_block in root_config.get("check", []):
        for check_body in check_block.values():
            blocks.extend(check_body.get("data", []))
    for block in blocks:
        for data_type, named_bodies in block.items():
            for data_name in named_bodies:
                found.append((data_type, data_name))
    return found


# Data sources that the provider works out locally, with no AWS call.
LOCAL_DATA_SOURCE_TYPES = ["aws_iam_policy_document", "aws_region", "aws_partition"]
OFFLINE_ORGANIZATION_ID = "o-abc5offline"
OFFLINE_ACCOUNT_ID = "000000000000"
# Every AWS service the root could call; all point at a closed local port, so
# an unexpected call fails at once instead of reaching AWS.
OFFLINE_ENDPOINT_SERVICES = [
    "ec2",
    "iam",
    "kms",
    "organizations",
    "s3",
    "sts",
]
UNREACHABLE_ENDPOINT = "http://127.0.0.1:9"


def offline_override_values(data_type: str) -> str:
    """HCL values for an override_data block of one data source type."""
    if data_type == "aws_caller_identity":
        return f'{{ account_id = "{OFFLINE_ACCOUNT_ID}" }}'
    if data_type == "aws_organizations_organization":
        return f'{{ id = "{OFFLINE_ORGANIZATION_ID}" }}'
    if data_type == "aws_vpcs":
        return "{ ids = [] }"
    return "{}"


def offline_evaluation_test_file(root_config: dict[str, list]) -> str:
    """Build a terraform test file that plans the root with no AWS access.

    The provider gets dummy credentials and unreachable endpoints; every data
    source that would call AWS is overridden. The one run block fails on
    purpose, and its error message carries the planned endpoint policy.
    """
    endpoint_lines = []
    for service in OFFLINE_ENDPOINT_SERVICES:
        endpoint_lines.append(f'    {service} = "{UNREACHABLE_ENDPOINT}"')
    endpoints = "\n".join(endpoint_lines)
    override_blocks = []
    for data_type, data_name in every_data_source(root_config):
        if data_type in LOCAL_DATA_SOURCE_TYPES:
            continue
        values = offline_override_values(data_type)
        override_blocks.append(
            "override_data {\n"
            f"  target = data.{data_type}.{data_name}\n"
            f"  values = {values}\n"
            "}\n"
        )
    overrides = "\n".join(override_blocks)
    return (
        'provider "aws" {\n'
        f'  region                      = "{REGION}"\n'
        '  access_key                  = "offline-test"\n'
        '  secret_key                  = "offline-test"\n'
        "  skip_credentials_validation = true\n"
        "  skip_requesting_account_id  = true\n"
        "  skip_metadata_api_check     = true\n"
        "  skip_region_validation      = true\n"
        "  max_retries                 = 1\n"
        "  endpoints {\n"
        f"{endpoints}\n"
        "  }\n"
        "}\n\n"
        f"{overrides}\n"
        'run "evaluate" {\n'
        "  command = plan\n\n"
        "  assert {\n"
        '    condition     = aws_vpc_endpoint.s3.policy == "abc-5-never-equal"\n'
        "    error_message = jsonencode({ policy = aws_vpc_endpoint.s3.policy })\n"
        "  }\n"
        "}\n"
    )


def evaluate_endpoint_policy_offline(
    work_directory: Path, environment: dict[str, str]
) -> dict:
    """Plan a copy of infra/foundation/ offline and return the S3 endpoint policy.

    `terraform test` plans with the provider pointed at nothing, so the
    policy is the one Terraform would send, whatever HCL form it is written in.
    """
    require_network_root()
    copy_directory = work_directory / "foundation"
    shutil.copytree(
        FOUNDATION_DIR, copy_directory, ignore=shutil.ignore_patterns(".terraform")
    )
    test_directory = copy_directory / "tests"
    test_directory.mkdir(exist_ok=True)
    test_file_text = offline_evaluation_test_file(load_root(FOUNDATION_DIR))
    (test_directory / "abc5_offline.tftest.hcl").write_text(test_file_text)
    terraform_environment = dict(environment)
    terraform_environment["TF_DATA_DIR"] = str(work_directory / "tf-data")
    init_result = run_terraform(
        ["init", "-backend=false", "-input=false", "-lockfile=readonly"],
        copy_directory,
        terraform_environment,
    )
    assert init_result.returncode == 0, describe_result(init_result)

    test_result = run_terraform(
        ["test", "-json"], copy_directory, terraform_environment
    )

    for line in test_result.stdout.splitlines():
        message = json.loads(line)
        diagnostic = message.get("diagnostic", {})
        if diagnostic.get("summary") == "Test assertion failed":
            evaluated = json.loads(diagnostic["detail"])
            return json.loads(evaluated["policy"])
    raise AssertionError(
        "terraform test did not evaluate the endpoint policy\n"
        + describe_result(test_result)
    )


# --- Endpoint policy checks (offline and live) --------------------------------


def as_list(value: object) -> list:
    """Return a policy field that may be a single value or a list as a list."""
    if isinstance(value, list):
        return value
    return [value]


def policy_statements(policy: dict) -> list[dict]:
    """Return a policy's statements as a list."""
    return as_list(policy.get("Statement", []))


def statements_by_sid(policy: dict) -> dict[str, dict]:
    """Map each statement's Sid to the statement."""
    statements = {}
    for statement in policy_statements(policy):
        statements[statement.get("Sid", "")] = statement
    return statements


def is_open_principal(statement: dict) -> bool:
    """Say whether a statement's principal is everyone ("*" or {"AWS": "*"})."""
    principal = statement.get("Principal")
    if principal == "*":
        return True
    if isinstance(principal, dict):
        return as_list(principal.get("AWS", [])) == ["*"]
    return False


def organization_condition_values(statement: dict) -> list[str] | None:
    """Return the aws:ResourceOrgID values of a StringEquals condition, or None.

    Only StringEquals counts: it fails when the key is missing, and it does no
    wildcard matching (design 3.2, test plan TC11).
    """
    conditions = statement.get("Condition", {})
    string_equals = conditions.get("StringEquals", {})
    for condition_key, values in string_equals.items():
        if condition_key.lower() == ORGANIZATION_CONDITION_KEY.lower():
            return as_list(values)
    return None


def is_organization_statement(statement: dict, organization_id: str) -> bool:
    """Say whether a statement is the organization statement for this organization."""
    values = organization_condition_values(statement)
    is_allow = statement.get("Effect") == "Allow"
    return is_allow and values == [organization_id]


def bucket_name_of(resource_arn: str) -> str:
    """Return the bucket name of an S3 bucket or object ARN."""
    without_prefix = resource_arn.removeprefix("arn:aws:s3:::")
    return without_prefix.split("/")[0]


def statement_bucket_names(statement: dict) -> list[str]:
    """Return the bucket names a statement's resources name, sorted, no repeats."""
    names = set()
    for resource_arn in as_list(statement.get("Resource", [])):
        names.add(bucket_name_of(resource_arn))
    return sorted(names)


def aws_owned_statements(policy: dict, organization_id: str) -> list[dict]:
    """Return the Allow statements that are not the organization statement."""
    statements = []
    for statement in policy_statements(policy):
        if statement.get("Effect") != "Allow":
            continue
        if is_organization_statement(statement, organization_id):
            continue
        statements.append(statement)
    return statements


def aws_owned_bucket_names(policy: dict, organization_id: str) -> list[str]:
    """Return every bucket named in the AWS-owned statements, sorted, no repeats."""
    names = set()
    for statement in aws_owned_statements(policy, organization_id):
        names.update(statement_bucket_names(statement))
    return sorted(names)


def condition_operators(statement: dict) -> list[str]:
    """Return the condition operators a statement uses."""
    return list(statement.get("Condition", {}))


def is_read_only_action(action: str) -> bool:
    """Say whether an S3 action only reads (Get or List), with no wildcard."""
    is_read = action.startswith("s3:Get") or action.startswith("s3:List")
    return is_read and "*" not in action


def endpoint_policy_problems(policy: dict, organization_id: str) -> list[str]:
    """List every way the policy breaks test plan TC12 (empty when it is fine)."""
    problems = []
    for statement in policy_statements(policy):
        sid = statement.get("Sid", "<no Sid>")
        for forbidden_field in ["NotResource", "NotAction", "NotPrincipal"]:
            if forbidden_field in statement:
                problems.append(f"{sid}: uses {forbidden_field}")
        for operator in condition_operators(statement):
            for marker in MISSING_KEY_OPERATOR_MARKERS:
                if marker in operator:
                    problems.append(f"{sid}: operator {operator} passes a missing key")
        if statement.get("Effect") != "Allow":
            continue
        if is_organization_statement(statement, organization_id):
            continue
        for resource_arn in as_list(statement.get("Resource", [])):
            bucket = bucket_name_of(resource_arn)
            if bucket not in AWS_OWNED_BUCKETS:
                problems.append(f"{sid}: allows {resource_arn} without the org check")
        for action in as_list(statement.get("Action", [])):
            if not is_read_only_action(action):
                problems.append(f"{sid}: allows {action} on AWS-owned buckets")
    return problems


def aws_owned_bucket_problems(bucket_names: list[str]) -> list[str]:
    """List AWS-owned bucket names that break test plan TC14."""
    problems = []
    for bucket in bucket_names:
        if AMAZON_LINUX_2_BUCKET_PATTERN.match(bucket):
            problems.append(f"{bucket} is an Amazon Linux 2 repository bucket")
        regions = REGION_IN_NAME_PATTERN.findall(bucket)
        if regions != [REGION]:
            problems.append(f"{bucket} names regions {regions}, not only {REGION}")
        if "*" in bucket or "?" in bucket:
            problems.append(f"{bucket} has a wildcard")
    return problems


def design_policy_problems(policy: dict, organization_id: str) -> list[str]:
    """List every difference between a policy and design 3.2's two statements."""
    problems = []
    statements = statements_by_sid(policy)
    expected_sids = sorted([ORGANIZATION_STATEMENT_SID, AWS_OWNED_STATEMENT_SID])
    if sorted(statements) != expected_sids:
        problems.append(f"statement Sids {sorted(statements)}, not {expected_sids}")
        return problems
    organization = statements[ORGANIZATION_STATEMENT_SID]
    if organization.get("Effect") != "Allow":
        problems.append("OrganizationBuckets is not Allow")
    if not is_open_principal(organization):
        problems.append(
            f"OrganizationBuckets principal {organization.get('Principal')}"
        )
    if as_list(organization.get("Action")) != ["s3:*"]:
        problems.append(f"OrganizationBuckets action {organization.get('Action')}")
    if as_list(organization.get("Resource")) != ["*"]:
        problems.append(f"OrganizationBuckets resource {organization.get('Resource')}")
    expected_condition = {"StringEquals": {ORGANIZATION_CONDITION_KEY: organization_id}}
    actual_condition = organization.get("Condition", {})
    if organization_condition_values(organization) != [organization_id]:
        problems.append(f"OrganizationBuckets condition {actual_condition}")
    if list(actual_condition) != list(expected_condition):
        problems.append(f"OrganizationBuckets operators {list(actual_condition)}")
    aws_owned = statements[AWS_OWNED_STATEMENT_SID]
    if aws_owned.get("Effect") != "Allow":
        problems.append("AwsOwnedBuckets is not Allow")
    if not is_open_principal(aws_owned):
        problems.append(f"AwsOwnedBuckets principal {aws_owned.get('Principal')}")
    if as_list(aws_owned.get("Action")) != AWS_OWNED_ACTIONS:
        problems.append(f"AwsOwnedBuckets action {aws_owned.get('Action')}")
    expected_resources = []
    for bucket in AWS_OWNED_BUCKETS:
        expected_resources.append(f"arn:aws:s3:::{bucket}/*")
    actual_resources = sorted(as_list(aws_owned.get("Resource", [])))
    if actual_resources != expected_resources:
        problems.append(f"AwsOwnedBuckets resources {actual_resources}")
    if "Condition" in aws_owned:
        problems.append(f"AwsOwnedBuckets has a condition {aws_owned['Condition']}")
    return problems


# --- Live: finding the network -------------------------------------------------


def tags_as_dict(tag_list: list[dict] | None) -> dict[str, str]:
    """Turn an AWS [{Key, Value}] tag list into a dictionary."""
    tags = {}
    if tag_list is None:
        return tags
    for tag in tag_list:
        tags[tag["Key"]] = tag["Value"]
    return tags


def missing_cost_tags(tag_list: list[dict] | None) -> list[str]:
    """Return the cost tags that are missing or have the wrong value."""
    tags = tags_as_dict(tag_list)
    missing = []
    for tag_key, tag_value in COST_TAGS.items():
        if tags.get(tag_key) != tag_value:
            missing.append(f"{tag_key}={tags.get(tag_key)!r}")
    return missing


def vpcs_named(ec2_client: object, name: str) -> list[dict]:
    """Return every VPC in the region whose Name tag is this name."""
    response = ec2_client.describe_vpcs(
        Filters=[{"Name": "tag:Name", "Values": [name]}]
    )
    return response["Vpcs"]


def find_network_vpc(ec2_client: object) -> dict:
    """Return the network's VPC, found by its Name tag; fails unless exactly one."""
    vpcs = vpcs_named(ec2_client, VPC_NAME)
    assert len(vpcs) == 1, f"{len(vpcs)} VPCs have Name={VPC_NAME}"
    return vpcs[0]


def vpc_filter(vpc_id: str) -> list[dict]:
    """EC2 filter list that selects one VPC's resources."""
    return [{"Name": "vpc-id", "Values": [vpc_id]}]


def vpc_subnets(ec2_client: object, vpc_id: str) -> list[dict]:
    """Return every subnet in the VPC."""
    paginator = ec2_client.get_paginator("describe_subnets")
    subnets = []
    for page in paginator.paginate(Filters=vpc_filter(vpc_id)):
        subnets.extend(page["Subnets"])
    return subnets


def private_subnets(ec2_client: object, vpc_id: str) -> list[dict]:
    """Return the VPC's subnets that carry the private tier tag."""
    filters = vpc_filter(vpc_id)
    filters.append(
        {"Name": f"tag:{PRIVATE_TIER_TAG_KEY}", "Values": [PRIVATE_TIER_TAG_VALUE]}
    )
    response = ec2_client.describe_subnets(Filters=filters)
    return response["Subnets"]


def vpc_route_tables(ec2_client: object, vpc_id: str) -> list[dict]:
    """Return every route table in the VPC, the main one included."""
    paginator = ec2_client.get_paginator("describe_route_tables")
    route_tables = []
    for page in paginator.paginate(Filters=vpc_filter(vpc_id)):
        route_tables.extend(page["RouteTables"])
    return route_tables


def main_route_table(route_tables: list[dict]) -> dict:
    """Return the VPC's main route table."""
    for route_table in route_tables:
        for association in route_table.get("Associations", []):
            if association.get("Main") is True:
                return route_table
    raise AssertionError("the VPC has no main route table")


def route_table_of_subnet(route_tables: list[dict], subnet_id: str) -> dict:
    """Return the table a subnet uses: its explicit association, else the main one."""
    for route_table in route_tables:
        for association in route_table.get("Associations", []):
            if association.get("SubnetId") == subnet_id:
                return route_table
    return main_route_table(route_tables)


def vpc_endpoints(ec2_client: object, vpc_id: str) -> list[dict]:
    """Return every VPC endpoint in the VPC, in any state."""
    response = ec2_client.describe_vpc_endpoints(Filters=vpc_filter(vpc_id))
    return response["VpcEndpoints"]


def s3_prefix_list_id(ec2_client: object) -> str:
    """Return the ID of the AWS-managed S3 prefix list for us-east-1."""
    response = ec2_client.describe_prefix_lists(
        Filters=[{"Name": "prefix-list-name", "Values": [S3_SERVICE_NAME]}]
    )
    prefix_lists = response["PrefixLists"]
    assert len(prefix_lists) == 1, prefix_lists
    return prefix_lists[0]["PrefixListId"]


def default_security_group(ec2_client: object, vpc_id: str) -> dict:
    """Return the VPC's default security group."""
    filters = vpc_filter(vpc_id)
    filters.append({"Name": "group-name", "Values": ["default"]})
    response = ec2_client.describe_security_groups(Filters=filters)
    groups = response["SecurityGroups"]
    assert len(groups) == 1, groups
    return groups[0]


def vpc_network_acls(ec2_client: object, vpc_id: str) -> list[dict]:
    """Return every network ACL in the VPC."""
    response = ec2_client.describe_network_acls(Filters=vpc_filter(vpc_id))
    return response["NetworkAcls"]


def default_network_acl(ec2_client: object, vpc_id: str) -> dict:
    """Return the VPC's default network ACL."""
    for network_acl in vpc_network_acls(ec2_client, vpc_id):
        if network_acl["IsDefault"]:
            return network_acl
    raise AssertionError("the VPC has no default network ACL")


def vpc_network_interfaces(ec2_client: object, vpc_id: str) -> list[dict]:
    """Return every network interface in the VPC."""
    paginator = ec2_client.get_paginator("describe_network_interfaces")
    interfaces = []
    for page in paginator.paginate(Filters=vpc_filter(vpc_id)):
        interfaces.extend(page["NetworkInterfaces"])
    return interfaces


def ec2_arn(account_id: str, resource_kind: str, resource_id: str) -> str:
    """Return the ARN of an EC2 resource in this account and region."""
    return f"arn:aws:ec2:{REGION}:{account_id}:{resource_kind}/{resource_id}"


# --- Live: snapshots (TC42, TC55) ----------------------------------------------


def sort_key(value: object) -> str:
    """A stable sort key for a list of dictionaries."""
    return json.dumps(value, sort_keys=True, default=str)


def sorted_records(records: list) -> list:
    """Return a list of dictionaries in a stable order."""
    return sorted(records, key=sort_key)


def network_snapshot(ec2_client: object, kms_client: object, vpc_id: str) -> dict:
    """Read the network, the ABC-4 key and its alias into one comparable dictionary.

    Read-only. Includes everything the tests must leave unchanged, including
    each subnet's free address count.
    """
    vpc = ec2_client.describe_vpcs(VpcIds=[vpc_id])["Vpcs"][0]
    dns_support = ec2_client.describe_vpc_attribute(
        VpcId=vpc_id, Attribute="enableDnsSupport"
    )
    dns_hostnames = ec2_client.describe_vpc_attribute(
        VpcId=vpc_id, Attribute="enableDnsHostnames"
    )
    subnets = []
    for subnet in vpc_subnets(ec2_client, vpc_id):
        subnets.append(
            {
                "SubnetId": subnet["SubnetId"],
                "CidrBlock": subnet["CidrBlock"],
                "AvailabilityZoneId": subnet["AvailabilityZoneId"],
                "AvailableIpAddressCount": subnet["AvailableIpAddressCount"],
                "MapPublicIpOnLaunch": subnet["MapPublicIpOnLaunch"],
                "AssignIpv6AddressOnCreation": subnet["AssignIpv6AddressOnCreation"],
                "State": subnet["State"],
                "Tags": tags_as_dict(subnet.get("Tags")),
            }
        )
    route_tables = []
    for route_table in vpc_route_tables(ec2_client, vpc_id):
        associations = []
        for association in route_table.get("Associations", []):
            associations.append(
                {
                    "RouteTableAssociationId": association["RouteTableAssociationId"],
                    "Main": association.get("Main"),
                    "SubnetId": association.get("SubnetId"),
                    "State": association.get("AssociationState", {}).get("State"),
                }
            )
        route_tables.append(
            {
                "RouteTableId": route_table["RouteTableId"],
                "Routes": sorted_records(route_table["Routes"]),
                "Associations": sorted_records(associations),
                "Tags": tags_as_dict(route_table.get("Tags")),
            }
        )
    endpoints = []
    for endpoint in vpc_endpoints(ec2_client, vpc_id):
        policy = json.loads(endpoint.get("PolicyDocument", "{}"))
        endpoints.append(
            {
                "VpcEndpointId": endpoint["VpcEndpointId"],
                "VpcEndpointType": endpoint["VpcEndpointType"],
                "ServiceName": endpoint["ServiceName"],
                "State": endpoint["State"],
                "Policy": policy,
                "RouteTableIds": sorted(endpoint.get("RouteTableIds", [])),
                "Tags": tags_as_dict(endpoint.get("Tags")),
            }
        )
    security_group = default_security_group(ec2_client, vpc_id)
    network_acls = []
    for network_acl in vpc_network_acls(ec2_client, vpc_id):
        acl_associations = []
        for association in network_acl.get("Associations", []):
            acl_associations.append(association["SubnetId"])
        network_acls.append(
            {
                "NetworkAclId": network_acl["NetworkAclId"],
                "IsDefault": network_acl["IsDefault"],
                "Entries": sorted_records(network_acl["Entries"]),
                "SubnetIds": sorted(acl_associations),
                "Tags": tags_as_dict(network_acl.get("Tags")),
            }
        )
    key = kms_client.describe_key(KeyId=KEY_ALIAS)["KeyMetadata"]
    return {
        "vpc": {
            "VpcId": vpc["VpcId"],
            "CidrBlock": vpc["CidrBlock"],
            "State": vpc["State"],
            "IsDefault": vpc["IsDefault"],
            "DhcpOptionsId": vpc.get("DhcpOptionsId"),
            "Ipv6": vpc.get("Ipv6CidrBlockAssociationSet", []),
            "EnableDnsSupport": dns_support["EnableDnsSupport"]["Value"],
            "EnableDnsHostnames": dns_hostnames["EnableDnsHostnames"]["Value"],
            "Tags": tags_as_dict(vpc.get("Tags")),
        },
        "subnets": sorted_records(subnets),
        "route_tables": sorted_records(route_tables),
        "endpoints": sorted_records(endpoints),
        "default_security_group": {
            "GroupId": security_group["GroupId"],
            "IpPermissions": sorted_records(security_group["IpPermissions"]),
            "IpPermissionsEgress": sorted_records(
                security_group["IpPermissionsEgress"]
            ),
            "Tags": tags_as_dict(security_group.get("Tags")),
        },
        "network_acls": sorted_records(network_acls),
        "kms_key": {
            "KeyId": key["KeyId"],
            "Arn": key["Arn"],
            "KeyState": key["KeyState"],
            "CreationDate": key["CreationDate"].isoformat(),
            "DeletionDate": str(key.get("DeletionDate")),
        },
        "kms_alias": key_alias_targets(kms_client),
    }


def key_alias_targets(kms_client: object) -> list[str]:
    """Return the TargetKeyId of every alias named like the ABC-4 alias."""
    targets = []
    paginator = kms_client.get_paginator("list_aliases")
    for page in paginator.paginate():
        for alias in page["Aliases"]:
            if alias["AliasName"] == KEY_ALIAS:
                targets.append(alias.get("TargetKeyId"))
    return targets


# --- Live: subnet groups the tests create (TC03, TC04) ---------------------------


def new_test_name() -> str:
    """Return a unique lower-case name for something a test creates."""
    run_id = new_run_id()
    return f"{TEST_NAME_PREFIX}{run_id.lower()}"


def cost_tag_list() -> list[dict]:
    """The four cost tags as an AWS [{Key, Value}] list."""
    tags = []
    for tag_key, tag_value in COST_TAGS.items():
        tags.append({"Key": tag_key, "Value": tag_value})
    return tags


class CreatedSubnetGroups:
    """Creates RDS and DMS subnet groups and removes them as admin.

    Each name is recorded before the create call, so a create that times out
    is still cleaned up.
    """

    def __init__(self, rds_admin: object, dms_admin: object) -> None:
        """Start with nothing created."""
        self.rds_admin = rds_admin
        self.dms_admin = dms_admin
        self.db_subnet_group_names: list[str] = []
        self.replication_subnet_group_names: list[str] = []

    def create_db_subnet_group(self, name: str, subnet_ids: list[str]) -> dict:
        """Create a tagged RDS DB subnet group from the given subnets."""
        self.db_subnet_group_names.append(name)
        response = self.rds_admin.create_db_subnet_group(
            DBSubnetGroupName=name,
            DBSubnetGroupDescription="ABC-5 test: RDS accepts the private subnets",
            SubnetIds=subnet_ids,
            Tags=cost_tag_list(),
        )
        return response["DBSubnetGroup"]

    def create_replication_subnet_group(self, name: str, subnet_ids: list[str]) -> dict:
        """Create a tagged DMS replication subnet group from the given subnets."""
        self.replication_subnet_group_names.append(name)
        response = self.dms_admin.create_replication_subnet_group(
            ReplicationSubnetGroupIdentifier=name,
            ReplicationSubnetGroupDescription="ABC-5 test: DMS accepts the subnets",
            SubnetIds=subnet_ids,
            Tags=cost_tag_list(),
        )
        return response["ReplicationSubnetGroup"]

    def remove_all(self) -> None:
        """Delete every group created; one failed deletion does not stop the rest."""
        failures = []
        for name in self.db_subnet_group_names:
            try:
                self.rds_admin.delete_db_subnet_group(DBSubnetGroupName=name)
            except self.rds_admin.exceptions.DBSubnetGroupNotFoundFault:
                continue
            # Any error: the remaining groups must still be deleted.
            except Exception as error:
                failures.append(f"DB subnet group {name}: {error}")
        for name in self.replication_subnet_group_names:
            try:
                self.dms_admin.delete_replication_subnet_group(
                    ReplicationSubnetGroupIdentifier=name
                )
            except self.dms_admin.exceptions.ResourceNotFoundFault:
                continue
            except Exception as error:
                failures.append(f"replication subnet group {name}: {error}")
        assert failures == [], f"delete these by hand: {failures}"


def db_subnet_group_exists(rds_client: object, name: str) -> bool:
    """Say whether an RDS DB subnet group exists."""
    try:
        rds_client.describe_db_subnet_groups(DBSubnetGroupName=name)
    except rds_client.exceptions.DBSubnetGroupNotFoundFault:
        return False
    return True


def replication_subnet_group_exists(dms_client: object, name: str) -> bool:
    """Say whether a DMS replication subnet group exists."""
    response = dms_client.describe_replication_subnet_groups(
        Filters=[{"Name": "replication-subnet-group-id", "Values": [name]}]
    )
    return response["ReplicationSubnetGroups"] != []


# --- Live: the Lambda probe in the private subnets (TC16 to TC19) -----------------

PROBE_OBJECT_KEY = "abc-5-probe.txt"
PROBE_OBJECT_TEXT = b"abc-5 network probe test object"
PROBE_RUNTIME = "python3.12"
PROBE_HANDLER = "probe.handler"
PROBE_TIMEOUT_SECONDS = 120
LAMBDA_ENI_POLICY_ARN = (
    "arn:aws:iam::aws:policy/service-role/AWSLambdaENIManagementAccess"
)
PROBE_ACCESS_POLICY_NAME = "abc-5-network-probe-access"
LAMBDA_TRUST_POLICY = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Principal": {"Service": "lambda.amazonaws.com"},
            "Action": "sts:AssumeRole",
        }
    ],
}

# The function the probe runs inside the private subnets. It has no log
# permissions on purpose, so Lambda creates no log group to clean up.
PROBE_FUNCTION_SOURCE = '''"""ABC-5 probe: reports what the private subnets reach."""

import re
import socket
import urllib.error
import urllib.request

import boto3
from botocore.config import Config

TIMEOUT_SECONDS = 8


def read_signed(check):
    """Read the first bytes of an object with the function's own role."""
    config = Config(
        connect_timeout=TIMEOUT_SECONDS,
        read_timeout=TIMEOUT_SECONDS,
        retries={"max_attempts": 1},
    )
    client = boto3.client("s3", region_name="us-east-1", config=config)
    try:
        response = client.get_object(
            Bucket=check["bucket"], Key=check["key"], Range="bytes=0-99"
        )
        body = response["Body"].read()
        return {"ok": True, "bytes": len(body)}
    except Exception as error:
        code = type(error).__name__
        if hasattr(error, "response"):
            code = error.response.get("Error", {}).get("Code", code)
        return {"ok": False, "error": code, "message": str(error)}


def read_unsigned(check):
    """Read the first bytes of a URL anonymously, as dnf does."""
    request = urllib.request.Request(check["url"], headers={"Range": "bytes=0-99"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            body = response.read()
            return {"ok": True, "status": response.status, "bytes": len(body)}
    except urllib.error.HTTPError as error:
        text = error.read().decode("utf-8", "replace")
        match = re.search("<Code>([^<]+)</Code>", text)
        code = str(error.code)
        if match is not None:
            code = match.group(1)
        return {"ok": False, "status": error.code, "error": code, "message": text}
    except Exception as error:
        return {"ok": False, "error": type(error).__name__, "message": str(error)}


def connect(check):
    """Open a TCP connection to port 443 of a host."""
    try:
        connection = socket.create_connection(
            (check["host"], 443), timeout=TIMEOUT_SECONDS
        )
        connection.close()
        return {"ok": True}
    except Exception as error:
        return {"ok": False, "error": type(error).__name__, "message": str(error)}


def handler(event, context):
    """Run each check in the event and return the results by name."""
    results = {}
    for name, check in event["checks"].items():
        if check["kind"] == "signed":
            results[name] = read_signed(check)
        elif check["kind"] == "unsigned":
            results[name] = read_unsigned(check)
        else:
            results[name] = connect(check)
    return results
'''


def probe_function_zip() -> bytes:
    """Build the probe function's deployment package in memory."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("probe.py", PROBE_FUNCTION_SOURCE)
    return buffer.getvalue()


def signed_read_check(bucket: str, key: str) -> dict:
    """Probe check: read an object with the function's role."""
    return {"kind": "signed", "bucket": bucket, "key": key}


def unsigned_read_check(url: str) -> dict:
    """Probe check: read a URL anonymously."""
    return {"kind": "unsigned", "url": url}


def connect_check(host: str) -> dict:
    """Probe check: open a TCP connection to port 443."""
    return {"kind": "connect", "host": host}


class NetworkProbe:
    """A short-lived Lambda function in the private subnets, and what it needs.

    Creates, as admin: a tagged test bucket with one object, a security group
    in the VPC that allows HTTPS out only, a role, and the function. Nothing
    is billed by the hour. remove() deletes all of it, waiting for Lambda to
    release the function's network interfaces before deleting the security
    group; it can be called more than once.
    """

    def __init__(self, session: object, vpc_id: str, subnet_ids: list[str]) -> None:
        """Choose unique names; create nothing yet."""
        self.s3 = session.client("s3", region_name=REGION)
        self.ec2 = session.client("ec2", region_name=REGION)
        self.iam = session.client("iam")
        self.logs = session.client("logs", region_name=REGION)
        self.lambda_client = session.client(
            "lambda",
            region_name=REGION,
            config=probe_lambda_config(),
        )
        self.vpc_id = vpc_id
        self.subnet_ids = subnet_ids
        name = new_test_name()
        self.bucket_name = f"{name}-probe"
        self.function_name = f"{name}-probe"
        self.role_name = f"{name}-probe"
        self.security_group_name = f"{name}-probe"
        self.security_group_id: str | None = None
        self.is_created = False
        self.is_removed = False

    def create(self) -> None:
        """Create the bucket, security group, role and function; wait until Active."""
        if self.is_created:
            return
        self.is_created = True
        self.create_test_bucket()
        self.create_security_group()
        role_arn = self.create_role()
        self.create_function(role_arn)

    def create_test_bucket(self) -> None:
        """Create the tagged test bucket in this account with one object."""
        self.s3.create_bucket(Bucket=self.bucket_name)
        self.s3.put_bucket_tagging(
            Bucket=self.bucket_name, Tagging={"TagSet": cost_tag_list()}
        )
        self.s3.put_object(
            Bucket=self.bucket_name, Key=PROBE_OBJECT_KEY, Body=PROBE_OBJECT_TEXT
        )

    def create_security_group(self) -> None:
        """Create the probe's own security group: HTTPS out only, nothing in."""
        tags = cost_tag_list()
        tags.append({"Key": "Name", "Value": self.security_group_name})
        response = self.ec2.create_security_group(
            GroupName=self.security_group_name,
            Description="ABC-5 network probe: HTTPS out only",
            VpcId=self.vpc_id,
            TagSpecifications=[{"ResourceType": "security-group", "Tags": tags}],
        )
        self.security_group_id = response["GroupId"]
        # A new group allows all traffic out; replace that with HTTPS only.
        self.ec2.revoke_security_group_egress(
            GroupId=self.security_group_id,
            IpPermissions=[{"IpProtocol": "-1", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}],
        )
        self.ec2.authorize_security_group_egress(
            GroupId=self.security_group_id,
            IpPermissions=[
                {
                    "IpProtocol": "tcp",
                    "FromPort": 443,
                    "ToPort": 443,
                    "IpRanges": [{"CidrIp": "0.0.0.0/0"}],
                }
            ],
        )

    def create_role(self) -> str:
        """Create the function's role: network interfaces and the test object only."""
        response = self.iam.create_role(
            RoleName=self.role_name,
            AssumeRolePolicyDocument=json.dumps(LAMBDA_TRUST_POLICY),
            Description="ABC-5 network probe (deleted by the test)",
            Tags=cost_tag_list(),
        )
        self.iam.attach_role_policy(
            RoleName=self.role_name, PolicyArn=LAMBDA_ENI_POLICY_ARN
        )
        access_policy = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": "s3:GetObject",
                    "Resource": f"arn:aws:s3:::{self.bucket_name}/{PROBE_OBJECT_KEY}",
                }
            ],
        }
        self.iam.put_role_policy(
            RoleName=self.role_name,
            PolicyName=PROBE_ACCESS_POLICY_NAME,
            PolicyDocument=json.dumps(access_policy),
        )
        return response["Role"]["Arn"]

    def create_function(self, role_arn: str) -> None:
        """Create the function in the private subnets and wait until it is Active."""
        deadline = time.monotonic() + 120
        while True:
            try:
                self.lambda_client.create_function(
                    FunctionName=self.function_name,
                    Runtime=PROBE_RUNTIME,
                    Role=role_arn,
                    Handler=PROBE_HANDLER,
                    Code={"ZipFile": probe_function_zip()},
                    Timeout=PROBE_TIMEOUT_SECONDS,
                    MemorySize=128,
                    VpcConfig={
                        "SubnetIds": self.subnet_ids,
                        "SecurityGroupIds": [self.security_group_id],
                    },
                    Tags=COST_TAGS,
                )
                break
            except self.lambda_client.exceptions.InvalidParameterValueException:
                # A new role takes a few seconds before Lambda can assume it.
                if time.monotonic() > deadline:
                    raise
                time.sleep(10)
        waiter = self.lambda_client.get_waiter("function_active_v2")
        waiter.wait(
            FunctionName=self.function_name,
            WaiterConfig={"Delay": 10, "MaxAttempts": PROBE_WAIT_SECONDS // 10},
        )

    def run(self, checks: dict[str, dict]) -> dict[str, dict]:
        """Invoke the function with these checks and return its results by name."""
        payload = json.dumps({"checks": checks})
        response = self.lambda_client.invoke(
            FunctionName=self.function_name, Payload=payload.encode()
        )
        body = response["Payload"].read()
        assert "FunctionError" not in response, body
        return json.loads(body)

    def probe_interfaces(self) -> list[dict]:
        """Return the network interfaces that use the probe's security group."""
        if self.security_group_id is None:
            return []
        response = self.ec2.describe_network_interfaces(
            Filters=[{"Name": "group-id", "Values": [self.security_group_id]}]
        )
        return response["NetworkInterfaces"]

    def wait_for_interfaces_to_go(self) -> list[str]:
        """Wait until Lambda has released the probe's interfaces; return any left."""
        deadline = time.monotonic() + INTERFACE_RELEASE_SECONDS
        interfaces = self.probe_interfaces()
        while interfaces != [] and time.monotonic() < deadline:
            time.sleep(30)
            interfaces = self.probe_interfaces()
        remaining = []
        for interface in interfaces:
            remaining.append(interface["NetworkInterfaceId"])
        return remaining

    def remove(self) -> None:
        """Delete everything the probe created; safe to call more than once."""
        if self.is_removed or not self.is_created:
            return
        failures = []
        self.remove_function(failures)
        remaining = self.wait_for_interfaces_to_go()
        if remaining != []:
            failures.append(f"interfaces not released: {remaining}")
        else:
            self.remove_security_group(failures)
        self.remove_role(failures)
        self.remove_test_bucket(failures)
        self.is_removed = failures == []
        assert failures == [], f"delete these by hand: {failures}"

    def remove_function(self, failures: list[str]) -> None:
        """Delete the function and any log group named after it."""
        try:
            self.lambda_client.delete_function(FunctionName=self.function_name)
        except self.lambda_client.exceptions.ResourceNotFoundException:
            pass
        # Any error: the other resources must still be deleted.
        except Exception as error:
            failures.append(f"function {self.function_name}: {error}")
        log_group_name = f"/aws/lambda/{self.function_name}"
        try:
            self.logs.delete_log_group(logGroupName=log_group_name)
        except self.logs.exceptions.ResourceNotFoundException:
            pass
        except Exception as error:
            failures.append(f"log group {log_group_name}: {error}")

    def remove_security_group(self, failures: list[str]) -> None:
        """Delete the probe's security group (its interfaces are gone by now)."""
        if self.security_group_id is None:
            return
        try:
            self.ec2.delete_security_group(GroupId=self.security_group_id)
        except Exception as error:
            if "InvalidGroup.NotFound" not in str(error):
                failures.append(f"security group {self.security_group_id}: {error}")

    def remove_role(self, failures: list[str]) -> None:
        """Delete the probe's role and its policies."""
        try:
            self.iam.detach_role_policy(
                RoleName=self.role_name, PolicyArn=LAMBDA_ENI_POLICY_ARN
            )
        except self.iam.exceptions.NoSuchEntityException:
            pass
        except Exception as error:
            failures.append(f"role policy attachment {self.role_name}: {error}")
        try:
            self.iam.delete_role_policy(
                RoleName=self.role_name, PolicyName=PROBE_ACCESS_POLICY_NAME
            )
        except self.iam.exceptions.NoSuchEntityException:
            pass
        except Exception as error:
            failures.append(f"role policy {self.role_name}: {error}")
        try:
            self.iam.delete_role(RoleName=self.role_name)
        except self.iam.exceptions.NoSuchEntityException:
            pass
        except Exception as error:
            failures.append(f"role {self.role_name}: {error}")

    def remove_test_bucket(self, failures: list[str]) -> None:
        """Delete every object version in the test bucket, then the bucket."""
        try:
            paginator = self.s3.get_paginator("list_object_versions")
            for page in paginator.paginate(Bucket=self.bucket_name):
                to_delete = []
                for version in page.get("Versions", []) + page.get("DeleteMarkers", []):
                    to_delete.append(
                        {"Key": version["Key"], "VersionId": version["VersionId"]}
                    )
                if to_delete:
                    self.s3.delete_objects(
                        Bucket=self.bucket_name, Delete={"Objects": to_delete}
                    )
            self.s3.delete_bucket(Bucket=self.bucket_name)
        except self.s3.exceptions.NoSuchBucket:
            pass
        except Exception as error:
            if "NoSuchBucket" not in str(error):
                failures.append(f"bucket {self.bucket_name}: {error}")


def probe_lambda_config() -> Config:
    """botocore settings for invoking the probe: wait longer than its timeout."""
    return Config(read_timeout=PROBE_TIMEOUT_SECONDS + 60, retries={"max_attempts": 1})


# --- Live: leftovers (TC55) -----------------------------------------------------


def find_leftovers(session: object, vpc_id: str) -> list[str]:
    """List everything the ABC-5 tests may have left in the account."""
    leftovers = []
    s3_client = session.client("s3", region_name=REGION)
    for bucket in s3_client.list_buckets()["Buckets"]:
        if bucket["Name"].startswith(TEST_NAME_PREFIX):
            leftovers.append(f"bucket {bucket['Name']}")
    lambda_client = session.client("lambda", region_name=REGION)
    for page in lambda_client.get_paginator("list_functions").paginate():
        for function in page["Functions"]:
            if function["FunctionName"].startswith(TEST_NAME_PREFIX):
                leftovers.append(f"function {function['FunctionName']}")
    iam_client = session.client("iam")
    for page in iam_client.get_paginator("list_roles").paginate():
        for role in page["Roles"]:
            if role["RoleName"].startswith(TEST_NAME_PREFIX):
                leftovers.append(f"role {role['RoleName']}")
    ec2_client = session.client("ec2", region_name=REGION)
    groups = ec2_client.describe_security_groups(Filters=vpc_filter(vpc_id))
    for group in groups["SecurityGroups"]:
        if group["GroupName"].startswith(TEST_NAME_PREFIX):
            leftovers.append(f"security group {group['GroupId']}")
    for interface in vpc_network_interfaces(ec2_client, vpc_id):
        leftovers.append(f"network interface {interface['NetworkInterfaceId']}")
    rds_client = session.client("rds", region_name=REGION)
    for page in rds_client.get_paginator("describe_db_subnet_groups").paginate():
        for group in page["DBSubnetGroups"]:
            if group["DBSubnetGroupName"].startswith(TEST_NAME_PREFIX):
                leftovers.append(f"DB subnet group {group['DBSubnetGroupName']}")
    dms_client = session.client("dms", region_name=REGION)
    dms_pages = dms_client.get_paginator("describe_replication_subnet_groups")
    for page in dms_pages.paginate():
        for group in page["ReplicationSubnetGroups"]:
            identifier = group["ReplicationSubnetGroupIdentifier"]
            if identifier.startswith(TEST_NAME_PREFIX):
                leftovers.append(f"replication subnet group {identifier}")
    logs_client = session.client("logs", region_name=REGION)
    log_groups = logs_client.describe_log_groups(
        logGroupNamePrefix=f"/aws/lambda/{TEST_NAME_PREFIX}"
    )
    for log_group in log_groups["logGroups"]:
        leftovers.append(f"log group {log_group['logGroupName']}")
    # Covers state, lock objects, old versions and delete markers.
    state_paginator = s3_client.get_paginator("list_object_versions")
    for page in state_paginator.paginate(
        Bucket=STATE_BUCKET, Prefix=NETWORK_LOOKUP_STATE_PREFIX
    ):
        for version in page.get("Versions", []) + page.get("DeleteMarkers", []):
            leftovers.append(f"state {version['Key']} {version['VersionId']}")
    return leftovers
