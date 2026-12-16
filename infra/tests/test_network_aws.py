"""Real-AWS checks of the ABC Bank private network (ABC-5).

Every test here is marked `aws` and is skipped unless ABC_RUN_AWS_TESTS=1 (see
conftest.py). Run them after infra/foundation/ has been applied and the
default VPC deleted (design 3.8).

Read-only, except where a test says it creates something: RDS and DMS subnet
groups, a Lambda probe in the private subnets (with its role, security group
and test bucket), and copies of the network_lookup root with state under
tests/abc-5/. Fixture teardown removes all of it even when a test fails. None
of it is billed by the hour.

No test changes or deletes the VPC, subnets, route tables, network ACL,
default security group, S3 endpoint, KMS key or alias, and none creates or
deletes a default VPC. The module takes a snapshot of the network, the key and
the alias before its first test; TC55, which must stay last, compares it with
one taken after every teardown.

Test names carry the test-plan case ID (docs/stories/ABC-5/test-plan.md), or
the design section for extra checks in docs/stories/ABC-5/design.md.
"""

import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import datetime

import boto3
import pytest
from aws_support import (
    ADMIN_PROFILE,
    ProbeRoot,
    ProbeRoots,
    profile_environment,
    remove_probe_root,
)
from infra_support import (
    BOOTSTRAP_DIR,
    COST_TAGS,
    FOUNDATION_DIR,
    NETWORK_LOOKUP_DIR,
    REGION,
    REPO_ROOT,
    STATE_BUCKET,
    describe_result,
    load_root,
    run_command,
    run_terraform,
)
from kms_support import KEY_ALIAS
from network_support import (
    AWS_OWNED_BUCKETS,
    FORBIDDEN_ROUTE_TARGETS,
    FOUNDATION_STATE_KEY,
    LOOKUP_RESOURCE_ADDRESS,
    MIN_FREE_ADDRESSES,
    NETWORK_LOOKUP_STATE_PREFIX,
    OPEN_DESTINATIONS,
    PRIVATE_SUBNET_CIDRS,
    PRIVATE_TIER_TAG_KEY,
    PRIVATE_TIER_TAG_VALUE,
    PROBE_OBJECT_KEY,
    S3_SERVICE_NAME,
    STATE_TYPES_NOT_BILLED_BY_THE_HOUR,
    TAGGING_API_WAIT_SECONDS,
    VPC_CIDR,
    VPC_NAME,
    CreatedSubnetGroups,
    NetworkProbe,
    aws_owned_bucket_names,
    aws_owned_bucket_problems,
    connect_check,
    db_subnet_group_exists,
    default_network_acl,
    default_security_group,
    design_policy_problems,
    ec2_arn,
    endpoint_policy_problems,
    find_leftovers,
    find_network_vpc,
    is_organization_statement,
    main_route_table,
    missing_cost_tags,
    network_snapshot,
    new_test_name,
    policy_statements,
    private_subnets,
    replication_subnet_group_exists,
    route_table_of_subnet,
    s3_prefix_list_id,
    signed_read_check,
    unsigned_read_check,
    vpc_endpoints,
    vpc_filter,
    vpc_network_interfaces,
    vpc_route_tables,
    vpc_subnets,
    vpcs_named,
)

# ABC-4's tests already have this plan helper; import it, don't copy it.
from test_kms_key_aws import save_plan

# Framework note: assigning `pytestmark` applies the `aws` marker to every
# test in this module, so conftest.py skips them all unless opted in.
pytestmark = pytest.mark.aws

FIRST_RUN_LOG = REPO_ROOT / "docs" / "stories" / "ABC-5" / "first-run.log"
DMS_SERVICE_ROLE = "dms-vpc-role"
ENDED_STATES = ["deleted", "deleting", "rejected", "failed", "expired"]

# A publicly readable object in a bucket outside the organization, in
# us-east-1 (NOAA's open-data bucket). Override if it ever moves; TC17's
# control read from the test runner shows whether it is still readable.
OUTSIDE_OBJECT_URL = os.environ.get(
    "ABC_5_OUTSIDE_OBJECT_URL",
    "https://noaa-ghcn-pds.s3.us-east-1.amazonaws.com/ghcnd-stations.txt",
)
# AL2023's dnf mirror list, read through the dual-stack host name dnf uses
# (design-feedback.md, Q1 note).
AL2023_BUCKET = "al2023-repos-us-east-1-de612dc2"
AL2023_OBJECT_KEY = os.environ.get(
    "ABC_5_AL2023_OBJECT_KEY", "core/mirrors/latest/x86_64/mirror.list"
)
AL2023_DUAL_STACK_URL = (
    f"https://{AL2023_BUCKET}.s3.dualstack.{REGION}.amazonaws.com/{AL2023_OBJECT_KEY}"
)
# Buckets for which design 3.2 gives a readable object (TC18).
AWS_OWNED_READABLE_URLS = {AL2023_BUCKET: AL2023_DUAL_STACK_URL}
PUBLIC_INTERNET_HOST = "example.com"
OTHER_REGION_S3_HOST = "s3.us-west-2.amazonaws.com"
SAME_REGION_S3_HOST = f"s3.{REGION}.amazonaws.com"


# --- fixtures ----------------------------------------------------------------


# Framework note: @pytest.fixture registers the function below as a fixture.
# A test that has a parameter with the same name receives what it returns.
# scope="module" means it is built once and shared by the tests in this file.
@pytest.fixture(scope="module")
def ec2_admin(admin_session: boto3.Session, account_id: str) -> object:
    """EC2 client as admin (read-only describe calls)."""
    return admin_session.client("ec2", region_name=REGION)


@pytest.fixture(scope="module")
def ec2_engineering(engineering_session: boto3.Session, account_id: str) -> object:
    """EC2 client as engineering (read-only describe calls)."""
    return engineering_session.client("ec2", region_name=REGION)


@pytest.fixture(scope="module")
def kms_admin(admin_session: boto3.Session, account_id: str) -> object:
    """KMS client as admin (reads of the key and its alias)."""
    return admin_session.client("kms", region_name=REGION)


@pytest.fixture(scope="module")
def network_vpc(ec2_admin: object) -> dict:
    """The network's VPC, found by its Name tag as AC7's lookup finds it."""
    return find_network_vpc(ec2_admin)


@pytest.fixture(scope="module")
def vpc_id(network_vpc: dict) -> str:
    """The network's VPC ID."""
    return network_vpc["VpcId"]


# Framework note: autouse=True makes every test in this file use the fixture
# without naming it, so the snapshot is taken before the first test runs.
@pytest.fixture(scope="module", autouse=True)
def network_before(ec2_admin: object, kms_admin: object, vpc_id: str) -> dict:
    """Snapshot of the network, the key and the alias before any ABC-5 test."""
    return network_snapshot(ec2_admin, kms_admin, vpc_id)


@pytest.fixture(scope="module")
def all_subnets(ec2_admin: object, vpc_id: str) -> list[dict]:
    """Every subnet in the VPC."""
    return vpc_subnets(ec2_admin, vpc_id)


@pytest.fixture(scope="module")
def tagged_private_subnets(ec2_admin: object, vpc_id: str) -> list[dict]:
    """The VPC's subnets selected by the private tier tag."""
    return private_subnets(ec2_admin, vpc_id)


@pytest.fixture(scope="module")
def private_subnet_ids(tagged_private_subnets: list[dict]) -> list[str]:
    """The private subnet IDs, sorted."""
    subnet_ids = []
    for subnet in tagged_private_subnets:
        subnet_ids.append(subnet["SubnetId"])
    return sorted(subnet_ids)


@pytest.fixture(scope="module")
def route_tables(ec2_admin: object, vpc_id: str) -> list[dict]:
    """Every route table in the VPC, the main one included."""
    return vpc_route_tables(ec2_admin, vpc_id)


@pytest.fixture(scope="module")
def subnet_route_tables(
    route_tables: list[dict], private_subnet_ids: list[str]
) -> dict[str, dict]:
    """The route table each private subnet uses, by subnet ID (TC06)."""
    tables = {}
    for subnet_id in private_subnet_ids:
        tables[subnet_id] = route_table_of_subnet(route_tables, subnet_id)
    return tables


@pytest.fixture(scope="module")
def s3_endpoints(ec2_admin: object, vpc_id: str) -> list[dict]:
    """The VPC's S3 endpoints."""
    endpoints = []
    for endpoint in vpc_endpoints(ec2_admin, vpc_id):
        if endpoint["ServiceName"] == S3_SERVICE_NAME:
            endpoints.append(endpoint)
    return endpoints


@pytest.fixture(scope="module")
def s3_endpoint(s3_endpoints: list[dict]) -> dict:
    """The VPC's one S3 endpoint."""
    assert len(s3_endpoints) == 1, s3_endpoints
    return s3_endpoints[0]


@pytest.fixture(scope="module")
def endpoint_policy(s3_endpoint: dict) -> dict:
    """The S3 endpoint's policy as it is in AWS now."""
    return json.loads(s3_endpoint["PolicyDocument"])


@pytest.fixture(scope="module")
def organization_id(admin_session: boto3.Session, account_id: str) -> str:
    """This organization's ID, read from AWS Organizations."""
    client = admin_session.client("organizations")
    response = client.describe_organization()
    return response["Organization"]["Id"]


@pytest.fixture(scope="module")
def prefix_list_id(ec2_admin: object) -> str:
    """The ID of the S3 prefix list for us-east-1."""
    return s3_prefix_list_id(ec2_admin)


@pytest.fixture(scope="module")
def subnet_groups(
    admin_session: boto3.Session, account_id: str
) -> Iterator[CreatedSubnetGroups]:
    """Creates RDS and DMS subnet groups; deletes them at the end."""
    groups = CreatedSubnetGroups(
        admin_session.client("rds", region_name=REGION),
        admin_session.client("dms", region_name=REGION),
    )
    # Framework note: `yield` hands the value to the tests; the code after it
    # runs once they have finished, even if one of them failed.
    yield groups
    groups.remove_all()


@pytest.fixture(scope="module")
def probe_holder(
    admin_session: boto3.Session, vpc_id: str, private_subnet_ids: list[str]
) -> Iterator[NetworkProbe]:
    """The Lambda probe, not yet created; teardown removes all it made."""
    probe = NetworkProbe(admin_session, vpc_id, private_subnet_ids)
    try:
        yield probe
    finally:
        probe.remove()


@pytest.fixture(scope="module")
def network_probe(probe_holder: NetworkProbe) -> NetworkProbe:
    """The Lambda probe, created and Active in the private subnets."""
    probe_holder.create()
    return probe_holder


@pytest.fixture
def probe_removed(probe_holder: NetworkProbe) -> None:
    """Make sure the probe and its network interfaces are gone (TC22, TC24, TC35)."""
    probe_holder.remove()


@pytest.fixture(scope="module")
def foundation_workdir(
    account_id: str, tmp_path_factory: pytest.TempPathFactory
) -> dict[str, str]:
    """Initialise infra/foundation/ against its real backend, as admin, read-only."""
    # Keep Terraform's working data out of the repo.
    environment = profile_environment(ADMIN_PROFILE)
    environment["TF_DATA_DIR"] = str(tmp_path_factory.mktemp("abc-5-foundation"))
    result = run_terraform(
        ["init", "-input=false", "-lockfile=readonly"], FOUNDATION_DIR, environment
    )
    assert result.returncode == 0, describe_result(result)
    return environment


@pytest.fixture(scope="module")
def lookup_roots(s3_admin: object) -> Iterator[ProbeRoots]:
    """Factory for copies of the network_lookup root; tears them all down at the end."""
    roots = ProbeRoots(s3_admin, NETWORK_LOOKUP_DIR, NETWORK_LOOKUP_STATE_PREFIX)
    yield roots
    roots.remove_all()


@pytest.fixture(scope="module")
def network_lookup(lookup_roots: ProbeRoots) -> ProbeRoot:
    """An initialised network_lookup root, standing in for ABC-6's session root."""
    probe = lookup_roots.create()
    result = probe.init()
    # Design D1: a failure here is state access, not the lookup.
    assert result.returncode == 0, (
        "terraform init of network_lookup as engineering failed (state access, "
        "not the VPC lookup):\n" + describe_result(result)
    )
    return probe


# --- helpers -----------------------------------------------------------------


def route_problems(route_table: dict, endpoint_id: str, prefix_list: str) -> list[str]:
    """List every route that is not `local` or the S3 prefix-list route (TC05)."""
    problems = []
    table_id = route_table["RouteTableId"]
    for route in route_table["Routes"]:
        gateway_id = route.get("GatewayId", "")
        if gateway_id.startswith("igw-") or gateway_id.startswith("vgw-"):
            problems.append(f"{table_id}: route to {gateway_id}")
        for target in FORBIDDEN_ROUTE_TARGETS:
            if target in route:
                problems.append(f"{table_id}: route to {target} {route[target]}")
        for destination_field in ["DestinationCidrBlock", "DestinationIpv6CidrBlock"]:
            if route.get(destination_field) in OPEN_DESTINATIONS:
                problems.append(f"{table_id}: route for {route[destination_field]}")
        is_local = gateway_id == "local"
        is_s3_route = (
            route.get("DestinationPrefixListId") == prefix_list
            and gateway_id == endpoint_id
        )
        if not is_local and not is_s3_route:
            problems.append(f"{table_id}: unexpected route {route}")
    return problems


def state_list(environment: dict[str, str]) -> list[str]:
    """Return the addresses in the foundation state (read-only)."""
    result = run_terraform(["state", "list"], FOUNDATION_DIR, environment)
    assert result.returncode == 0, describe_result(result)
    return result.stdout.split()


def plan_has_no_changes(environment: dict[str, str]) -> None:
    """Assert `terraform plan -detailed-exitcode` in foundation exits 0."""
    arguments = ["plan", "-detailed-exitcode", "-input=false", "-lock=false"]

    result = run_terraform(arguments, FOUNDATION_DIR, environment)

    assert result.returncode == 0, describe_result(result)


def planned_output(plan: dict, output_name: str) -> object:
    """Return an output value from a saved plan."""
    return plan["planned_values"]["outputs"][output_name]["value"]


def read_from_runner(url: str) -> int:
    """Read the first bytes of a URL anonymously from the test runner; return status."""
    request = urllib.request.Request(url, headers={"Range": "bytes=0-99"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def recorded_value(name: str) -> str:
    """Return a `name: value` line recorded in first-run.log before the apply."""
    assert FIRST_RUN_LOG.is_file(), f"{FIRST_RUN_LOG} does not exist"
    text = FIRST_RUN_LOG.read_text()
    match = re.search(rf"^\s*{name}:\s*(\S+)\s*$", text, re.MULTILINE)
    assert match is not None, f"{FIRST_RUN_LOG} has no `{name}:` line"
    return match.group(1)


def tags_by_resource(
    ec2_admin: object, vpc_id: str, network_vpc: dict, all_subnets: list[dict]
) -> dict[str, list[dict] | None]:
    """Map each network resource the story owns (Q1: defaults too) to its tags."""
    tags = {f"vpc {vpc_id}": network_vpc.get("Tags")}
    for subnet in all_subnets:
        tags[f"subnet {subnet['SubnetId']}"] = subnet.get("Tags")
    for route_table in vpc_route_tables(ec2_admin, vpc_id):
        tags[f"route table {route_table['RouteTableId']}"] = route_table.get("Tags")
    group = default_security_group(ec2_admin, vpc_id)
    tags[f"default security group {group['GroupId']}"] = group.get("Tags")
    network_acl = default_network_acl(ec2_admin, vpc_id)
    tags[f"default network ACL {network_acl['NetworkAclId']}"] = network_acl.get("Tags")
    for endpoint in vpc_endpoints(ec2_admin, vpc_id):
        tags[f"endpoint {endpoint['VpcEndpointId']}"] = endpoint.get("Tags")
    return tags


def tagged_arns(tagging_client: object) -> list[str]:
    """Every EC2 ARN the Tagging API returns for the four cost tags."""
    tag_filters = []
    for tag_key, tag_value in COST_TAGS.items():
        tag_filters.append({"Key": tag_key, "Values": [tag_value]})
    paginator = tagging_client.get_paginator("get_resources")
    arns = []
    for page in paginator.paginate(
        TagFilters=tag_filters,
        ResourceTypeFilters=[
            "ec2:vpc",
            "ec2:subnet",
            "ec2:route-table",
            "ec2:vpc-endpoint",
            "ec2:security-group",
            "ec2:network-acl",
        ],
    ):
        for mapping in page["ResourceTagMappingList"]:
            arns.append(mapping["ResourceARN"])
    return arns


# --- AC1 ---------------------------------------------------------------------


def test_tc01_one_available_vpc_with_subnets_in_two_zones(
    network_vpc: dict, all_subnets: list[dict], ec2_admin: object
) -> None:
    """The VPC is the only one with its name, available, not default, in us-east-1."""
    zones = set()
    for subnet in all_subnets:
        zones.add(subnet["AvailabilityZoneId"])
    states = set()
    for subnet in all_subnets:
        states.add(subnet["State"])

    assert ec2_admin.meta.region_name == REGION
    assert len(vpcs_named(ec2_admin, VPC_NAME)) == 1
    assert network_vpc["State"] == "available"
    assert network_vpc["IsDefault"] is False
    assert len(all_subnets) >= 2
    assert states == {"available"}
    assert len(zones) >= 2


def test_tc02_every_subnet_in_the_vpc_is_a_private_subnet(
    all_subnets: list[dict], private_subnet_ids: list[str]
) -> None:
    """The private-tier tag selects every subnet in the VPC: there is no public one."""
    every_subnet_id = []
    for subnet in all_subnets:
        every_subnet_id.append(subnet["SubnetId"])

    assert sorted(every_subnet_id) == private_subnet_ids
    assert len(private_subnet_ids) >= 2


def test_design_3_7_exactly_the_two_design_subnets(
    tagged_private_subnets: list[dict], network_vpc: dict
) -> None:
    """Two private subnets, in use1-az1 and use1-az2, with the design's /24s."""
    cidrs_by_zone = {}
    for subnet in tagged_private_subnets:
        cidrs_by_zone[subnet["AvailabilityZoneId"]] = subnet["CidrBlock"]

    assert cidrs_by_zone == PRIVATE_SUBNET_CIDRS
    assert network_vpc["CidrBlock"] == VPC_CIDR


def test_design_3_1_vpc_has_dns_support_and_host_names(
    ec2_admin: object, vpc_id: str
) -> None:
    """RDS and ABC-6's interface endpoints need both DNS settings on."""
    dns_support = ec2_admin.describe_vpc_attribute(
        VpcId=vpc_id, Attribute="enableDnsSupport"
    )
    dns_host_names = ec2_admin.describe_vpc_attribute(
        VpcId=vpc_id, Attribute="enableDnsHostnames"
    )

    assert dns_support["EnableDnsSupport"]["Value"] is True
    assert dns_host_names["EnableDnsHostnames"]["Value"] is True


def test_tc03_rds_accepts_the_private_subnets_for_a_db_subnet_group(
    subnet_groups: CreatedSubnetGroups, private_subnet_ids: list[str]
) -> None:
    """A tagged DB subnet group can be made from the private subnets, then deleted."""
    # Arrange
    name = new_test_name()

    # Act
    created = subnet_groups.create_db_subnet_group(name, private_subnet_ids)
    response = subnet_groups.rds_admin.describe_db_subnet_groups(DBSubnetGroupName=name)
    read_back = response["DBSubnetGroups"][0]
    subnet_groups.rds_admin.delete_db_subnet_group(DBSubnetGroupName=name)

    # Assert
    assert created["DBSubnetGroupName"] == name
    assert read_back["SubnetGroupStatus"] == "Complete"
    assert db_subnet_group_exists(subnet_groups.rds_admin, name) is False


def test_tc04_dms_accepts_the_private_subnets_for_a_replication_subnet_group(
    subnet_groups: CreatedSubnetGroups,
    private_subnet_ids: list[str],
    iam_admin: object,
) -> None:
    """A tagged DMS replication subnet group can be made, then deleted (Q7)."""
    # Arrange
    try:
        iam_admin.get_role(RoleName=DMS_SERVICE_ROLE)
    except iam_admin.exceptions.NoSuchEntityException:
        pytest.skip(f"the account has no {DMS_SERVICE_ROLE}; not created by this test")
    name = new_test_name()

    # Act
    subnet_groups.create_replication_subnet_group(name, private_subnet_ids)
    response = subnet_groups.dms_admin.describe_replication_subnet_groups(
        Filters=[{"Name": "replication-subnet-group-id", "Values": [name]}]
    )
    read_back = response["ReplicationSubnetGroups"][0]
    subnet_groups.dms_admin.delete_replication_subnet_group(
        ReplicationSubnetGroupIdentifier=name
    )

    # Assert
    assert read_back["SubnetGroupStatus"] == "Complete"
    assert replication_subnet_group_exists(subnet_groups.dms_admin, name) is False


# --- AC2 ---------------------------------------------------------------------


def test_tc05_no_route_table_in_the_vpc_leads_out(
    route_tables: list[dict], s3_endpoint: dict, prefix_list_id: str
) -> None:
    """Every route table, main included, has only `local` and the S3 route."""
    problems = []

    for route_table in route_tables:
        problems.extend(
            route_problems(route_table, s3_endpoint["VpcEndpointId"], prefix_list_id)
        )

    assert problems == []


def test_tc06_each_private_subnet_resolves_to_a_route_table_with_no_way_out(
    subnet_route_tables: dict[str, dict],
    private_subnet_ids: list[str],
    s3_endpoint: dict,
    prefix_list_id: str,
) -> None:
    """Each subnet's own or main route table passes TC05's checks."""
    problems = []

    for subnet_id in private_subnet_ids:
        route_table = subnet_route_tables[subnet_id]
        problems.extend(
            route_problems(route_table, s3_endpoint["VpcEndpointId"], prefix_list_id)
        )

    assert sorted(subnet_route_tables) == private_subnet_ids
    assert problems == []


def test_tc07_the_vpc_has_no_nat_gateway_in_any_state(
    ec2_admin: object, vpc_id: str
) -> None:
    """describe-nat-gateways for the VPC returns nothing, not even deleted ones (Q4)."""
    response = ec2_admin.describe_nat_gateways(Filter=vpc_filter(vpc_id))

    assert response["NatGateways"] == []


# --- AC3 ---------------------------------------------------------------------


def test_tc09_one_s3_gateway_endpoint_on_every_private_route_table(
    s3_endpoints: list[dict], subnet_route_tables: dict[str, dict]
) -> None:
    """Exactly one available S3 Gateway endpoint, on every table the subnets use."""
    assert len(s3_endpoints) == 1, s3_endpoints
    endpoint = s3_endpoints[0]

    missing_tables = []
    for route_table in subnet_route_tables.values():
        if route_table["RouteTableId"] not in endpoint["RouteTableIds"]:
            missing_tables.append(route_table["RouteTableId"])

    assert endpoint["VpcEndpointType"] == "Gateway"
    assert endpoint["ServiceName"] == S3_SERVICE_NAME
    assert endpoint["State"].lower() == "available"
    assert missing_tables == []


def test_design_3_7_endpoint_is_on_exactly_the_private_subnets_table(
    s3_endpoint: dict, subnet_route_tables: dict[str, dict], route_tables: list[dict]
) -> None:
    """The endpoint's route tables equal the subnets' one table, not the main one."""
    table_ids = set()
    for route_table in subnet_route_tables.values():
        table_ids.add(route_table["RouteTableId"])
    main_table_id = main_route_table(route_tables)["RouteTableId"]

    assert sorted(s3_endpoint["RouteTableIds"]) == sorted(table_ids)
    assert len(table_ids) == 1
    assert main_table_id not in table_ids


def test_tc10_each_private_route_table_routes_the_s3_prefix_list_to_the_endpoint(
    subnet_route_tables: dict[str, dict], s3_endpoint: dict, prefix_list_id: str
) -> None:
    """Each table the subnets use sends the us-east-1 S3 prefix list to the endpoint."""
    missing = []

    for route_table in subnet_route_tables.values():
        has_s3_route = False
        for route in route_table["Routes"]:
            is_prefix_list = route.get("DestinationPrefixListId") == prefix_list_id
            is_endpoint = route.get("GatewayId") == s3_endpoint["VpcEndpointId"]
            if is_prefix_list and is_endpoint:
                has_s3_route = True
        if not has_s3_route:
            missing.append(route_table["RouteTableId"])

    assert missing == []


def test_tc11_policy_allows_the_organizations_buckets_with_string_equals(
    endpoint_policy: dict, organization_id: str
) -> None:
    """An Allow requires aws:ResourceOrgID to equal this organization's ID exactly."""
    matching = []

    for statement in policy_statements(endpoint_policy):
        if is_organization_statement(statement, organization_id):
            matching.append(statement)

    assert len(matching) == 1, endpoint_policy
    statement = matching[0]
    assert list(statement["Condition"]) == ["StringEquals"]
    assert "s3:*" in json.dumps(statement["Action"])


def test_tc12_every_other_allow_names_only_aws_owned_buckets(
    endpoint_policy: dict, organization_id: str
) -> None:
    """No Allow reaches beyond the org or the named buckets; no Not*; no IfExists."""
    problems = endpoint_policy_problems(endpoint_policy, organization_id)

    assert problems == [], endpoint_policy


def test_tc13_aws_owned_buckets_are_exactly_the_design_list(
    endpoint_policy: dict, organization_id: str
) -> None:
    """The AWS-owned bucket names equal design 3.2's three: none missing, none extra."""
    bucket_names = aws_owned_bucket_names(endpoint_policy, organization_id)

    assert bucket_names == AWS_OWNED_BUCKETS


def test_tc14_no_aws_owned_bucket_is_amazon_linux_2_another_region_or_a_wildcard(
    endpoint_policy: dict, organization_id: str
) -> None:
    """Each AWS-owned bucket is a us-east-1 bucket, not AL2, with no wildcard."""
    bucket_names = aws_owned_bucket_names(endpoint_policy, organization_id)

    problems = aws_owned_bucket_problems(bucket_names)

    assert bucket_names != []
    assert problems == []


def test_design_3_7_endpoint_policy_is_exactly_design_3_2(
    endpoint_policy: dict, organization_id: str
) -> None:
    """The live policy equals design 3.2's two statements, with this org's ID."""
    problems = design_policy_problems(endpoint_policy, organization_id)

    assert problems == [], endpoint_policy


# --- AC3 and AC2: the probe in the private subnets ---------------------------


def test_tc16_an_organization_bucket_is_readable_from_the_private_subnets(
    network_probe: NetworkProbe,
) -> None:
    """The probe reads an object in a bucket of this account through the endpoint."""
    checks = {
        "organization_bucket": signed_read_check(
            network_probe.bucket_name, PROBE_OBJECT_KEY
        )
    }

    results = network_probe.run(checks)

    assert results["organization_bucket"]["ok"] is True, results


def test_tc17_a_bucket_outside_the_organization_is_refused_by_the_endpoint(
    network_probe: NetworkProbe,
) -> None:
    """A public object outside the org is readable from outside, refused inside."""
    # Arrange: the control read shows the object itself is public.
    control_status = read_from_runner(OUTSIDE_OBJECT_URL)
    assert control_status in [200, 206], (
        f"control read of {OUTSIDE_OBJECT_URL} gave {control_status}; set "
        "ABC_5_OUTSIDE_OBJECT_URL to another public object in us-east-1"
    )

    # Act
    results = network_probe.run({"outside": unsigned_read_check(OUTSIDE_OBJECT_URL)})

    # Assert
    outside = results["outside"]
    assert outside["ok"] is False, results
    assert outside["error"] == "AccessDenied", results


def test_tc18_aws_owned_repository_objects_are_readable_from_the_private_subnets(
    network_probe: NetworkProbe,
) -> None:
    """AL2023 content reads through the dual-stack host; buckets without an object
    are listed in the output.
    """
    # Arrange
    checks = {}
    for bucket, url in AWS_OWNED_READABLE_URLS.items():
        control_status = read_from_runner(url)
        assert control_status in [200, 206], (
            f"control read of {url} gave {control_status}; set "
            "ABC_5_AL2023_OBJECT_KEY to an object that exists"
        )
        checks[bucket] = unsigned_read_check(url)
    without_object = []
    for bucket in AWS_OWNED_BUCKETS:
        if bucket not in AWS_OWNED_READABLE_URLS:
            without_object.append(bucket)
    print(f"design gives no readable object for: {without_object}")

    # Act
    results = network_probe.run(checks)

    # Assert
    failed = {}
    for bucket, result in results.items():
        if result["ok"] is not True:
            failed[bucket] = result
    assert failed == {}


def test_tc19_nothing_in_the_private_subnets_reaches_the_internet(
    network_probe: NetworkProbe,
) -> None:
    """HTTPS to a public host and to S3 in another region both fail to connect."""
    checks = {
        "control_same_region_s3": connect_check(SAME_REGION_S3_HOST),
        "internet": connect_check(PUBLIC_INTERNET_HOST),
        "other_region_s3": connect_check(OTHER_REGION_S3_HOST),
    }

    results = network_probe.run(checks)

    # The control shows the probe can open connections at all.
    assert results["control_same_region_s3"]["ok"] is True, results
    assert results["internet"]["ok"] is False, results
    assert results["other_region_s3"]["ok"] is False, results


# --- AC3a --------------------------------------------------------------------


def test_tc20_no_internet_or_egress_only_gateway_is_attached(
    ec2_admin: object, vpc_id: str
) -> None:
    """No internet gateway and no egress-only gateway is attached to the VPC."""
    gateways = ec2_admin.describe_internet_gateways(
        Filters=[{"Name": "attachment.vpc-id", "Values": [vpc_id]}]
    )
    egress_only = ec2_admin.describe_egress_only_internet_gateways()

    attached_egress_only = []
    for gateway in egress_only["EgressOnlyInternetGateways"]:
        for attachment in gateway.get("Attachments", []):
            if attachment["VpcId"] == vpc_id:
                attached_egress_only.append(gateway["EgressOnlyInternetGatewayId"])

    assert gateways["InternetGateways"] == []
    assert attached_egress_only == []


def test_tc21_no_vpn_transit_gateway_or_peering_connection(
    ec2_admin: object, vpc_id: str
) -> None:
    """The VPC has no virtual private gateway, transit attachment or peering."""
    # Arrange
    vpn_gateways = ec2_admin.describe_vpn_gateways(
        Filters=[{"Name": "attachment.vpc-id", "Values": [vpc_id]}]
    )
    transit_attachments = ec2_admin.describe_transit_gateway_vpc_attachments(
        Filters=vpc_filter(vpc_id)
    )
    peerings = []
    for side in ["requester-vpc-info.vpc-id", "accepter-vpc-info.vpc-id"]:
        response = ec2_admin.describe_vpc_peering_connections(
            Filters=[{"Name": side, "Values": [vpc_id]}]
        )
        peerings.extend(response["VpcPeeringConnections"])

    # Act
    found = []
    for gateway in vpn_gateways["VpnGateways"]:
        for attachment in gateway.get("VpcAttachments", []):
            if attachment["VpcId"] == vpc_id and attachment["State"] != "detached":
                found.append(gateway["VpnGatewayId"])
    for attachment in transit_attachments["TransitGatewayVpcAttachments"]:
        if attachment["State"] not in ENDED_STATES:
            found.append(attachment["TransitGatewayAttachmentId"])
    for peering in peerings:
        if peering["Status"]["Code"] not in ENDED_STATES:
            found.append(peering["VpcPeeringConnectionId"])

    # Assert
    assert found == []


def test_tc22_nothing_in_the_vpc_has_a_public_or_elastic_ip(
    probe_removed: None, ec2_admin: object, vpc_id: str
) -> None:
    """After the probe's teardown, no interface has a public IP and no EIP is used."""
    interfaces = vpc_network_interfaces(ec2_admin, vpc_id)
    interface_ids = []
    public_interfaces = []
    for interface in interfaces:
        interface_ids.append(interface["NetworkInterfaceId"])
        if interface.get("Association", {}).get("PublicIp"):
            public_interfaces.append(interface["NetworkInterfaceId"])
    addresses = ec2_admin.describe_addresses()["Addresses"]

    used_in_vpc = []
    for address in addresses:
        if address.get("NetworkInterfaceId") in interface_ids:
            used_in_vpc.append(address["PublicIp"])

    assert public_interfaces == []
    assert used_in_vpc == []


# --- AC3b --------------------------------------------------------------------


def test_tc23_default_security_group_has_no_rules(
    ec2_admin: object, vpc_id: str
) -> None:
    """The default group has no inbound or outbound rule, IPv4 or IPv6."""
    group = default_security_group(ec2_admin, vpc_id)

    rules = ec2_admin.describe_security_group_rules(
        Filters=[{"Name": "group-id", "Values": [group["GroupId"]]}]
    )

    assert group["IpPermissions"] == []
    assert group["IpPermissionsEgress"] == []
    assert rules["SecurityGroupRules"] == []


# --- AC3c --------------------------------------------------------------------


def test_tc24_each_private_subnet_has_at_least_200_free_addresses(
    probe_removed: None, ec2_admin: object, vpc_id: str
) -> None:
    """After the probe's teardown, AvailableIpAddressCount is >= 200 in each subnet."""
    too_full = {}

    for subnet in private_subnets(ec2_admin, vpc_id):
        if subnet["AvailableIpAddressCount"] < MIN_FREE_ADDRESSES:
            too_full[subnet["SubnetId"]] = subnet["AvailableIpAddressCount"]

    assert too_full == {}


# --- AC3d --------------------------------------------------------------------


@pytest.mark.parametrize("profile", ["admin", "engineering"])
def test_tc26_there_is_no_default_vpc_in_us_east_1(
    profile: str, ec2_admin: object, ec2_engineering: object
) -> None:
    """describe-vpcs is-default=true returns nothing, as admin and as engineering."""
    if profile == "admin":
        ec2_client = ec2_admin
    else:
        ec2_client = ec2_engineering

    response = ec2_client.describe_vpcs(
        Filters=[{"Name": "is-default", "Values": ["true"]}]
    )

    assert response["Vpcs"] == []


def test_tc27_there_is_no_default_subnet_in_us_east_1(ec2_admin: object) -> None:
    """describe-subnets default-for-az=true returns nothing."""
    response = ec2_admin.describe_subnets(
        Filters=[{"Name": "default-for-az", "Values": ["true"]}]
    )

    assert response["Subnets"] == []


# --- AC4 ---------------------------------------------------------------------


def test_tc30_no_subnet_maps_public_ipv6_or_customer_owned_addresses(
    all_subnets: list[dict],
) -> None:
    """MapPublicIpOnLaunch, AssignIpv6AddressOnCreation and the CoIP flag are false."""
    problems = []

    for subnet in all_subnets:
        for setting in [
            "MapPublicIpOnLaunch",
            "AssignIpv6AddressOnCreation",
            "MapCustomerOwnedIpOnLaunch",
        ]:
            if subnet.get(setting, False) is not False:
                problems.append(f"{subnet['SubnetId']} {setting}")

    assert problems == []


# --- AC5 ---------------------------------------------------------------------


def test_tc32_tagging_api_finds_every_network_resource_by_the_cost_tags(
    admin_session: boto3.Session,
    account_id: str,
    vpc_id: str,
    all_subnets: list[dict],
    route_tables: list[dict],
    s3_endpoint: dict,
    ec2_admin: object,
) -> None:
    """get-resources with the four tags returns all 8 network ARNs (design 3.7)."""
    # Arrange
    tagging_client = admin_session.client(
        "resourcegroupstaggingapi", region_name=REGION
    )
    expected = [ec2_arn(account_id, "vpc", vpc_id)]
    for subnet in all_subnets:
        expected.append(ec2_arn(account_id, "subnet", subnet["SubnetId"]))
    for route_table in route_tables:
        expected.append(ec2_arn(account_id, "route-table", route_table["RouteTableId"]))
    expected.append(ec2_arn(account_id, "vpc-endpoint", s3_endpoint["VpcEndpointId"]))
    group = default_security_group(ec2_admin, vpc_id)
    expected.append(ec2_arn(account_id, "security-group", group["GroupId"]))
    network_acl = default_network_acl(ec2_admin, vpc_id)
    expected.append(ec2_arn(account_id, "network-acl", network_acl["NetworkAclId"]))

    # Act: the Tagging API can lag behind new tags by a minute or two.
    deadline = time.monotonic() + TAGGING_API_WAIT_SECONDS
    missing = expected
    while missing != [] and time.monotonic() < deadline:
        found = tagged_arns(tagging_client)
        missing = []
        for arn in expected:
            if arn not in found:
                missing.append(arn)
        if missing != []:
            time.sleep(10)

    # Assert
    assert len(expected) == 8, expected
    assert missing == []


def test_tc33_every_network_resource_has_the_four_cost_tags(
    ec2_admin: object, vpc_id: str, network_vpc: dict, all_subnets: list[dict]
) -> None:
    """VPC, subnets, all route tables, default SG and NACL, endpoint: all tagged."""
    problems = {}

    for resource, tags in tags_by_resource(
        ec2_admin, vpc_id, network_vpc, all_subnets
    ).items():
        missing = missing_cost_tags(tags)
        if missing != []:
            problems[resource] = missing

    assert problems == {}


# --- AC6 ---------------------------------------------------------------------


def test_tc34_foundation_state_holds_no_resource_billed_by_the_hour(
    foundation_workdir: dict[str, str], ec2_admin: object, vpc_id: str
) -> None:
    """Every resource type in foundation's state is on the not-hourly list."""
    problems = []

    for address in state_list(foundation_workdir):
        if address.startswith("data."):
            continue
        resource_type = address.split(".")[0]
        if resource_type not in STATE_TYPES_NOT_BILLED_BY_THE_HOUR:
            problems.append(address)
    for endpoint in vpc_endpoints(ec2_admin, vpc_id):
        if endpoint["VpcEndpointType"] != "Gateway":
            problems.append(
                f"{endpoint['VpcEndpointId']} {endpoint['VpcEndpointType']}"
            )

    assert problems == []


def test_tc35_the_vpc_has_no_network_interface(
    probe_removed: None, ec2_admin: object, vpc_id: str
) -> None:
    """After the probe's teardown the VPC has no interface: nothing billed is in it."""
    interfaces = vpc_network_interfaces(ec2_admin, vpc_id)

    interface_ids = []
    for interface in interfaces:
        interface_ids.append(interface["NetworkInterfaceId"])
    assert interface_ids == []


# --- AC7 ---------------------------------------------------------------------


def test_tc37_lookup_root_plans_as_engineering_and_finds_the_network(
    network_lookup: ProbeRoot, vpc_id: str, private_subnet_ids: list[str]
) -> None:
    """Engineering plans a root that finds the VPC and subnets by tag (Q6)."""
    plan = save_plan(network_lookup, network_lookup.environment, [])

    assert planned_output(plan, "vpc_id") == vpc_id
    assert planned_output(plan, "private_subnet_ids") == private_subnet_ids
    assert len(private_subnet_ids) >= 2


def test_tc38_lookup_root_plans_as_admin_and_finds_the_same_network(
    network_lookup: ProbeRoot, vpc_id: str, private_subnet_ids: list[str]
) -> None:
    """The same root plans as admin with the same IDs."""
    plan = save_plan(network_lookup, profile_environment(ADMIN_PROFILE), [])

    assert planned_output(plan, "vpc_id") == vpc_id
    assert planned_output(plan, "private_subnet_ids") == private_subnet_ids


def test_tc39_plan_with_an_unknown_vpc_name_fails_naming_the_lookup(
    network_lookup: ProbeRoot,
) -> None:
    """A VPC name that matches nothing fails the plan at data.aws_vpc."""
    arguments = ["plan", "-input=false", "-var=vpc_name=abc-5-no-such-vpc"]

    # As admin, so a missing permission can't be the reason it fails.
    result = run_terraform(
        arguments, network_lookup.directory, profile_environment(ADMIN_PROFILE)
    )

    assert result.returncode != 0, describe_result(result)
    assert "data.aws_vpc.core_banking" in result.stderr


def test_tc39_plan_with_a_subnet_tag_matching_nothing_fails_naming_the_lookup(
    network_lookup: ProbeRoot,
) -> None:
    """A tier tag that matches no subnet fails the plan instead of returning []."""
    arguments = ["plan", "-input=false", "-var=private_subnet_tier=abc-5-no-such-tier"]

    result = run_terraform(
        arguments, network_lookup.directory, profile_environment(ADMIN_PROFILE)
    )

    # Terraform names the lookup as `data "aws_subnets" "private"` in a
    # postcondition failure, with ANSI colour codes in stderr.
    plain_stderr = re.sub(r"\x1b\[[0-9;]*m", "", result.stderr)

    assert result.returncode != 0, describe_result(result)
    assert 'data "aws_subnets" "private"' in plain_stderr, describe_result(result)


def test_tc40_the_lookup_can_only_find_this_network(
    ec2_admin: object, vpc_id: str
) -> None:
    """One VPC has the name; no subnet outside it has the private tier tag."""
    tier_filter = [
        {"Name": f"tag:{PRIVATE_TIER_TAG_KEY}", "Values": [PRIVATE_TIER_TAG_VALUE]}
    ]
    tagged_subnets = ec2_admin.describe_subnets(Filters=tier_filter)["Subnets"]

    outside = []
    for subnet in tagged_subnets:
        if subnet["VpcId"] != vpc_id:
            outside.append(subnet["SubnetId"])

    assert len(vpcs_named(ec2_admin, VPC_NAME)) == 1
    assert outside == []


# --- AC8 ---------------------------------------------------------------------


def test_tc42_destroying_a_session_root_leaves_the_network_in_place(
    probe_removed: None,
    lookup_roots: ProbeRoots,
    ec2_admin: object,
    kms_admin: object,
    vpc_id: str,
) -> None:
    """Engineering applies and destroys a lookup root; the network is unchanged."""
    # Arrange
    before = network_snapshot(ec2_admin, kms_admin, vpc_id)
    probe = lookup_roots.create()
    probe.init_or_fail()
    save_plan(probe, probe.environment, [])
    apply_result = probe.terraform(["apply", "-input=false", "probe.tfplan"])
    assert apply_result.returncode == 0, describe_result(apply_result)
    destroy_plan = save_plan(probe, probe.environment, ["-destroy"])
    planned_changes = []
    for change in destroy_plan["resource_changes"]:
        planned_changes.append((change["address"], change["change"]["actions"]))
    # Stop here unless the plan deletes only the probe's own resource.
    assert planned_changes == [(LOOKUP_RESOURCE_ADDRESS, ["delete"])]

    # Act
    destroy_result = probe.terraform(["apply", "-input=false", "probe.tfplan"])

    # Assert
    assert destroy_result.returncode == 0, describe_result(destroy_result)
    after = network_snapshot(ec2_admin, kms_admin, vpc_id)
    assert after == before


def test_tc44_foundation_plan_shows_no_changes_after_apply(
    foundation_workdir: dict[str, str],
) -> None:
    """As admin, the network's root plans no changes (defaults and policy held)."""
    plan_has_no_changes(foundation_workdir)


# --- AC8b --------------------------------------------------------------------


def test_tc46_key_is_the_same_enabled_key_older_than_the_endpoint(
    kms_admin: object, s3_endpoint: dict
) -> None:
    """The alias's key is enabled, customer-managed, and the one recorded before.

    The run log holds the SHA-256 of the KeyId, not the ID itself, so the key ID
    is not published in the repo.
    """
    # Arrange
    recorded_key_id_sha256 = recorded_value("kms_key_id_sha256_before")
    recorded_created = datetime.fromisoformat(recorded_value("kms_key_created_before"))

    # Act
    key = kms_admin.describe_key(KeyId=KEY_ALIAS)["KeyMetadata"]

    # Assert
    assert key["KeyState"] == "Enabled"
    assert key["KeyManager"] == "CUSTOMER"
    assert "DeletionDate" not in key
    assert hashlib.sha256(key["KeyId"].encode()).hexdigest() == recorded_key_id_sha256
    difference = key["CreationDate"] - recorded_created
    assert abs(difference.total_seconds()) < 1, (key["CreationDate"], recorded_created)
    assert key["CreationDate"] < s3_endpoint["CreationTimestamp"]


def test_tc47_exactly_one_alias_points_at_the_key(kms_admin: object) -> None:
    """There is one alias/abc-bank-kms-key and it targets the TC46 key."""
    key = kms_admin.describe_key(KeyId=KEY_ALIAS)["KeyMetadata"]

    targets = []
    paginator = kms_admin.get_paginator("list_aliases")
    for page in paginator.paginate():
        for alias in page["Aliases"]:
            if alias["AliasName"] == KEY_ALIAS:
                targets.append(alias.get("TargetKeyId"))

    assert targets == [key["KeyId"]]


def test_tc48_foundation_plan_shows_no_changes(
    foundation_workdir: dict[str, str],
) -> None:
    """As admin, `terraform plan -detailed-exitcode` in foundation exits 0."""
    plan_has_no_changes(foundation_workdir)


def test_tc49_key_and_alias_keep_their_state_addresses(
    foundation_workdir: dict[str, str],
) -> None:
    """The key and alias are at the same addresses; no moved/removed/import block."""
    addresses = state_list(foundation_workdir)
    foundation = load_root(FOUNDATION_DIR)

    assert "aws_kms_key.core_banking" in addresses
    assert "aws_kms_alias.core_banking" in addresses
    for block_kind in ["moved", "removed", "import"]:
        assert foundation.get(block_kind, []) == [], block_kind


def test_tc51_abc_3_and_abc_4_aws_tests_pass_beside_abc_5_resources(
    lookup_roots: ProbeRoots,
) -> None:
    """ABC-3's and ABC-4's AWS tests pass while ABC-5's probe state exists."""
    # Arrange
    probe = lookup_roots.create()
    probe.init_or_fail()
    save_plan(probe, probe.environment, [])
    apply_result = probe.terraform(["apply", "-input=false", "probe.tfplan"])
    assert apply_result.returncode == 0, describe_result(apply_result)

    # Act: the opt-in variable is already set, or this test would have been skipped.
    result = run_command(
        [
            sys.executable,
            "-m",
            "pytest",
            "-m",
            "aws",
            "infra/tests/test_state_bucket_aws.py",
            "infra/tests/test_kms_key_aws.py",
        ],
        REPO_ROOT,
        timeout_seconds=3600,
    )

    # Assert
    assert result.returncode == 0, describe_result(result)


# --- ABC-3 regression --------------------------------------------------------


def test_tc54_bootstrap_unchanged_and_network_state_encrypted_aes256(
    bootstrap_workdir: dict[str, str], s3_admin: object
) -> None:
    """Bootstrap plans no changes; the network root's state is under its key, AES256."""
    arguments = ["plan", "-detailed-exitcode", "-input=false", "-lock=false"]

    result = run_terraform(arguments, BOOTSTRAP_DIR, bootstrap_workdir)
    head = s3_admin.head_object(Bucket=STATE_BUCKET, Key=FOUNDATION_STATE_KEY)

    assert result.returncode == 0, describe_result(result)
    assert head["ServerSideEncryption"] == "AES256"


# --- Cleanup. Keep this test last: it removes the fixtures' own resources. -----


def test_tc55_teardown_leaves_nothing_and_the_network_unchanged(
    network_before: dict,
    probe_holder: NetworkProbe,
    subnet_groups: CreatedSubnetGroups,
    lookup_roots: ProbeRoots,
    admin_session: boto3.Session,
    s3_admin: object,
    ec2_admin: object,
    kms_admin: object,
    vpc_id: str,
) -> None:
    """After every teardown nothing ABC-5 made is left, and the network is as before."""
    # Act: the same calls the fixtures make in teardown.
    probe_holder.remove()
    subnet_groups.remove_all()
    for created_probe in lookup_roots.created:
        remove_probe_root(created_probe, s3_admin)

    # Assert: deletions take a little while to show in list calls.
    deadline = time.monotonic() + TAGGING_API_WAIT_SECONDS
    leftovers = find_leftovers(admin_session, vpc_id)
    while leftovers != [] and time.monotonic() < deadline:
        time.sleep(10)
        leftovers = find_leftovers(admin_session, vpc_id)
    assert leftovers == []
    after = network_snapshot(ec2_admin, kms_admin, vpc_id)
    assert after == network_before
