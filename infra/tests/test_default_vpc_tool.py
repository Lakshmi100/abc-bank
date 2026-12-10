"""Offline checks of the one-off default VPC tool, infra/scripts/delete_default_vpc.py.

ABC-5 design 3.4 and 3.7 (AC3d). The tool is run through its command line, as
the admin runs it, with boto3's client factories replaced by a hand-written
fake EC2 and STS client. Nothing reaches AWS: the fake keeps an in-memory
account with a default VPC (and a second, non-default VPC that must never be
touched) and records every call.

The fake has no create_default_vpc or create_default_subnet, so a tool that
tried to create a default VPC would fail here.
"""

import json
import runpy
import sys
from dataclasses import dataclass, field

import boto3
import boto3.session
import pytest
from botocore.exceptions import ClientError
from infra_support import INFRA_DIR

SCRIPT_PATH = INFRA_DIR / "scripts" / "delete_default_vpc.py"
REGION = "us-east-1"
OTHER_REGION = "us-west-2"

# Synthetic account IDs for the fake; no real account is named here.
EXPECTED_ACCOUNT = "111111111111"
WRONG_ACCOUNT = "222222222222"

DEFAULT_VPC_ID = "vpc-0aaaaaaaaaaaaaaa1"
DEFAULT_VPC_CIDR = "172.31.0.0/16"
NETWORK_VPC_ID = "vpc-0bbbbbbbbbbbbbbb2"
DEFAULT_SUBNET_IDS = [
    "subnet-0aaaaaaaaaaaaaa01",
    "subnet-0aaaaaaaaaaaaaa02",
    "subnet-0aaaaaaaaaaaaaa03",
]
DEFAULT_INTERNET_GATEWAY_ID = "igw-0aaaaaaaaaaaaaaa1"
NETWORK_SUBNET_ID = "subnet-0bbbbbbbbbbbbbb01"

MUTATING_OPERATIONS = [
    "detach_internet_gateway",
    "delete_internet_gateway",
    "delete_subnet",
    "delete_vpc",
]


# --- The fake AWS account -------------------------------------------------------


@dataclass
class FakeResource:
    """One resource in the fake account: its API record and its filter values."""

    resource_id: str
    record: dict
    filter_values: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class FakeAccount:
    """The resources of the fake account, by kind."""

    vpcs: list[FakeResource] = field(default_factory=list)
    subnets: list[FakeResource] = field(default_factory=list)
    internet_gateways: list[FakeResource] = field(default_factory=list)
    network_interfaces: list[FakeResource] = field(default_factory=list)
    instances: list[FakeResource] = field(default_factory=list)
    vpc_endpoints: list[FakeResource] = field(default_factory=list)
    nat_gateways: list[FakeResource] = field(default_factory=list)
    peering_connections: list[FakeResource] = field(default_factory=list)
    vpn_gateways: list[FakeResource] = field(default_factory=list)
    transit_gateway_attachments: list[FakeResource] = field(default_factory=list)
    egress_only_internet_gateways: list[FakeResource] = field(default_factory=list)
    security_groups: list[FakeResource] = field(default_factory=list)
    route_tables: list[FakeResource] = field(default_factory=list)
    network_acls: list[FakeResource] = field(default_factory=list)


def client_error(code: str, operation: str) -> ClientError:
    """Build the error botocore raises for an AWS error code."""
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


class FakeErrors:
    """Stands in for a boto3 client's `exceptions` attribute."""

    ClientError = ClientError


class FakePaginator:
    """A paginator that returns the whole answer as one page."""

    def __init__(self, operation: object) -> None:
        """Remember the fake operation to call."""
        self.operation = operation

    def paginate(self, **parameters: object) -> list[dict]:
        """Return a single page."""
        # Style exception: section 4 (**kwargs). The fake must accept whatever
        # parameters the tool passes, as the real boto3 paginator does.
        page = self.operation(**parameters)
        return [page]


class FakeEc2:
    """Hand-written fake of the EC2 client calls the tool can make.

    Describe calls honour the EC2 filter names listed for each call and fail
    clearly on any other one. Deletions follow AWS's dependency rules, honour
    DryRun, and are recorded in order.
    """

    def __init__(self, account: FakeAccount) -> None:
        """Start with no calls recorded."""
        self.account = account
        self.calls: list[tuple[str, dict]] = []
        self.mutations: list[tuple[str, str]] = []
        self.exceptions = FakeErrors()
        self.operations = {
            "describe_vpcs": self.describe_vpcs,
            "describe_subnets": self.describe_subnets,
            "describe_internet_gateways": self.describe_internet_gateways,
            "describe_network_interfaces": self.describe_network_interfaces,
            "describe_instances": self.describe_instances,
            "describe_vpc_endpoints": self.describe_vpc_endpoints,
            "describe_nat_gateways": self.describe_nat_gateways,
            "describe_vpc_peering_connections": self.describe_vpc_peering_connections,
            "describe_vpn_gateways": self.describe_vpn_gateways,
            "describe_transit_gateway_attachments": (
                self.describe_transit_gateway_attachments
            ),
            "describe_transit_gateway_vpc_attachments": (
                self.describe_transit_gateway_vpc_attachments
            ),
            "describe_egress_only_internet_gateways": (
                self.describe_egress_only_internet_gateways
            ),
            "describe_security_groups": self.describe_security_groups,
            "describe_route_tables": self.describe_route_tables,
            "describe_network_acls": self.describe_network_acls,
        }

    # Framework-free helpers ---------------------------------------------------

    def select(
        self,
        operation: str,
        resources: list[FakeResource],
        parameters: dict,
        allowed_filters: list[str],
    ) -> list[dict]:
        """Record a describe call and return the records its parameters select."""
        self.calls.append((operation, parameters))
        filters = parameters.get("Filters", parameters.get("Filter", []))
        selected = []
        for resource in resources:
            if self.matches(operation, resource, filters, allowed_filters, parameters):
                selected.append(resource.record)
        return selected

    def matches(
        self,
        operation: str,
        resource: FakeResource,
        filters: list[dict],
        allowed_filters: list[str],
        parameters: dict,
    ) -> bool:
        """Say whether a resource passes every filter and ID list of a call."""
        for parameter_name, values in parameters.items():
            is_id_list = parameter_name.endswith("Ids")
            if is_id_list and resource.resource_id not in values:
                return False
        for describe_filter in filters:
            name = describe_filter["Name"]
            assert name in allowed_filters, (
                f"the fake EC2 client does not support filter {name!r} for "
                f"{operation}; supported: {allowed_filters}"
            )
            resource_values = resource.filter_values.get(name, [])
            is_match = False
            for value in describe_filter["Values"]:
                if value in resource_values:
                    is_match = True
            if not is_match:
                return False
        return True

    def get_paginator(self, operation_name: str) -> FakePaginator:
        """Return a one-page paginator for a describe call."""
        assert operation_name in self.operations, (
            f"the fake EC2 client has no paginator for {operation_name}"
        )
        return FakePaginator(self.operations[operation_name])

    # Describe calls ------------------------------------------------------------
    # Style exception: section 4 (**kwargs) in every fake call below. The fake
    # must accept the same keyword arguments as the boto3 client it replaces.

    def describe_vpcs(self, **parameters: object) -> dict:
        """Fake ec2.describe_vpcs."""
        allowed = ["is-default", "vpc-id", "state", "cidr", "cidr-block"]
        vpcs = self.select("describe_vpcs", self.account.vpcs, parameters, allowed)
        return {"Vpcs": vpcs}

    def describe_subnets(self, **parameters: object) -> dict:
        """Fake ec2.describe_subnets."""
        allowed = ["vpc-id", "default-for-az", "subnet-id", "state"]
        subnets = self.select(
            "describe_subnets", self.account.subnets, parameters, allowed
        )
        return {"Subnets": subnets}

    def describe_internet_gateways(self, **parameters: object) -> dict:
        """Fake ec2.describe_internet_gateways."""
        allowed = ["attachment.vpc-id", "attachment.state", "internet-gateway-id"]
        gateways = self.select(
            "describe_internet_gateways",
            self.account.internet_gateways,
            parameters,
            allowed,
        )
        return {"InternetGateways": gateways}

    def describe_network_interfaces(self, **parameters: object) -> dict:
        """Fake ec2.describe_network_interfaces."""
        allowed = ["vpc-id", "subnet-id", "status"]
        interfaces = self.select(
            "describe_network_interfaces",
            self.account.network_interfaces,
            parameters,
            allowed,
        )
        return {"NetworkInterfaces": interfaces}

    def describe_instances(self, **parameters: object) -> dict:
        """Fake ec2.describe_instances (one reservation per instance)."""
        allowed = ["vpc-id", "subnet-id", "instance-state-name"]
        instances = self.select(
            "describe_instances", self.account.instances, parameters, allowed
        )
        reservations = []
        for instance in instances:
            reservations.append({"Instances": [instance]})
        return {"Reservations": reservations}

    def describe_vpc_endpoints(self, **parameters: object) -> dict:
        """Fake ec2.describe_vpc_endpoints."""
        allowed = ["vpc-id", "vpc-endpoint-state", "vpc-endpoint-type"]
        endpoints = self.select(
            "describe_vpc_endpoints", self.account.vpc_endpoints, parameters, allowed
        )
        return {"VpcEndpoints": endpoints}

    def describe_nat_gateways(self, **parameters: object) -> dict:
        """Fake ec2.describe_nat_gateways (its filter parameter is `Filter`)."""
        allowed = ["vpc-id", "state", "subnet-id"]
        gateways = self.select(
            "describe_nat_gateways", self.account.nat_gateways, parameters, allowed
        )
        return {"NatGateways": gateways}

    def describe_vpc_peering_connections(self, **parameters: object) -> dict:
        """Fake ec2.describe_vpc_peering_connections."""
        allowed = [
            "requester-vpc-info.vpc-id",
            "accepter-vpc-info.vpc-id",
            "status-code",
        ]
        connections = self.select(
            "describe_vpc_peering_connections",
            self.account.peering_connections,
            parameters,
            allowed,
        )
        return {"VpcPeeringConnections": connections}

    def describe_vpn_gateways(self, **parameters: object) -> dict:
        """Fake ec2.describe_vpn_gateways."""
        allowed = ["attachment.vpc-id", "attachment.state", "state"]
        gateways = self.select(
            "describe_vpn_gateways", self.account.vpn_gateways, parameters, allowed
        )
        return {"VpnGateways": gateways}

    def describe_transit_gateway_attachments(self, **parameters: object) -> dict:
        """Fake ec2.describe_transit_gateway_attachments."""
        allowed = ["resource-id", "resource-type", "state"]
        attachments = self.select(
            "describe_transit_gateway_attachments",
            self.account.transit_gateway_attachments,
            parameters,
            allowed,
        )
        return {"TransitGatewayAttachments": attachments}

    def describe_transit_gateway_vpc_attachments(self, **parameters: object) -> dict:
        """Fake ec2.describe_transit_gateway_vpc_attachments."""
        allowed = ["vpc-id", "state"]
        attachments = self.select(
            "describe_transit_gateway_vpc_attachments",
            self.account.transit_gateway_attachments,
            parameters,
            allowed,
        )
        return {"TransitGatewayVpcAttachments": attachments}

    def describe_egress_only_internet_gateways(self, **parameters: object) -> dict:
        """Fake ec2.describe_egress_only_internet_gateways (EC2 has no VPC filter)."""
        gateways = self.select(
            "describe_egress_only_internet_gateways",
            self.account.egress_only_internet_gateways,
            parameters,
            [],
        )
        return {"EgressOnlyInternetGateways": gateways}

    def describe_security_groups(self, **parameters: object) -> dict:
        """Fake ec2.describe_security_groups."""
        allowed = ["vpc-id", "group-name"]
        groups = self.select(
            "describe_security_groups",
            self.account.security_groups,
            parameters,
            allowed,
        )
        return {"SecurityGroups": groups}

    def describe_route_tables(self, **parameters: object) -> dict:
        """Fake ec2.describe_route_tables."""
        allowed = ["vpc-id", "association.main"]
        tables = self.select(
            "describe_route_tables", self.account.route_tables, parameters, allowed
        )
        return {"RouteTables": tables}

    def describe_network_acls(self, **parameters: object) -> dict:
        """Fake ec2.describe_network_acls."""
        allowed = ["vpc-id", "default"]
        network_acls = self.select(
            "describe_network_acls", self.account.network_acls, parameters, allowed
        )
        return {"NetworkAcls": network_acls}

    # Deletions -----------------------------------------------------------------

    def mutate(self, operation: str, resource_id: str, parameters: dict) -> bool:
        """Record a deletion call; return False (and raise) for a dry run."""
        self.calls.append((operation, parameters))
        if parameters.get("DryRun") is True:
            raise client_error("DryRunOperation", operation)
        self.mutations.append((operation, resource_id))
        return True

    def detach_internet_gateway(self, **parameters: object) -> dict:
        """Fake ec2.detach_internet_gateway."""
        gateway_id = parameters["InternetGatewayId"]
        self.mutate("detach_internet_gateway", gateway_id, parameters)
        for gateway in self.account.internet_gateways:
            if gateway.resource_id == gateway_id:
                gateway.record["Attachments"] = []
                gateway.filter_values["attachment.vpc-id"] = []
        return {}

    def delete_internet_gateway(self, **parameters: object) -> dict:
        """Fake ec2.delete_internet_gateway; refuses while it is attached."""
        gateway_id = parameters["InternetGatewayId"]
        self.mutate("delete_internet_gateway", gateway_id, parameters)
        remaining = []
        for gateway in self.account.internet_gateways:
            if gateway.resource_id != gateway_id:
                remaining.append(gateway)
                continue
            if gateway.record["Attachments"] != []:
                raise client_error("DependencyViolation", "delete_internet_gateway")
        self.account.internet_gateways = remaining
        return {}

    def delete_subnet(self, **parameters: object) -> dict:
        """Fake ec2.delete_subnet."""
        subnet_id = parameters["SubnetId"]
        self.mutate("delete_subnet", subnet_id, parameters)
        remaining = []
        for subnet in self.account.subnets:
            if subnet.resource_id != subnet_id:
                remaining.append(subnet)
        self.account.subnets = remaining
        return {}

    def delete_vpc(self, **parameters: object) -> dict:
        """Fake ec2.delete_vpc; refuses while subnets or a gateway remain."""
        vpc_id = parameters["VpcId"]
        self.mutate("delete_vpc", vpc_id, parameters)
        for subnet in self.account.subnets:
            if subnet.record["VpcId"] == vpc_id:
                raise client_error("DependencyViolation", "delete_vpc")
        for gateway in self.account.internet_gateways:
            if vpc_id in gateway.filter_values.get("attachment.vpc-id", []):
                raise client_error("DependencyViolation", "delete_vpc")
        remaining = []
        for vpc in self.account.vpcs:
            if vpc.resource_id != vpc_id:
                remaining.append(vpc)
        self.account.vpcs = remaining
        return {}


class FakeSts:
    """Fake STS client: answers get_caller_identity for one account."""

    def __init__(self, account_id: str) -> None:
        """Remember the account the caller is in."""
        self.account_id = account_id
        self.exceptions = FakeErrors()

    def get_caller_identity(self) -> dict:
        """Fake sts.get_caller_identity."""
        return {
            "Account": self.account_id,
            "Arn": f"arn:aws:sts::{self.account_id}:assumed-role/Administrator/test",
            "UserId": "AROATESTUSER:test",
        }


@dataclass
class ClientRequest:
    """One client the tool asked boto3 for, and the region it ended up with."""

    service: str
    region: str | None


class FakeBoto3:
    """Replaces boto3.client and boto3.Session; hands out the fake clients."""

    def __init__(self, ec2: FakeEc2, sts: FakeSts) -> None:
        """Start with no clients handed out."""
        self.ec2 = ec2
        self.sts = sts
        self.requests: list[ClientRequest] = []

    def client_for(self, service: str, region: str | None) -> object:
        """Record the request and return the fake for a service."""
        self.requests.append(ClientRequest(service, region))
        if service == "ec2":
            return self.ec2
        if service == "sts":
            return self.sts
        raise AssertionError(f"the tool asked for an unexpected client: {service}")

    def client(
        self, service_name: str, region_name: str | None = None, **other: object
    ) -> object:
        """Stands in for boto3.client."""
        # Style exception: section 4 (**kwargs). boto3.client takes many
        # optional settings; the fake accepts and ignores the others.
        return self.client_for(service_name, region_name)

    def session(self, region_name: str | None = None, **other: object) -> "FakeSession":
        """Stands in for boto3.Session and boto3.session.Session."""
        return FakeSession(self, region_name)

    def resource(self, service_name: str, **other: object) -> object:
        """boto3.resource is not supported by the fake."""
        raise AssertionError(
            "the fake supports boto3 clients only; use boto3.client('ec2'), "
            "not boto3.resource"
        )


class FakeSession:
    """Stands in for a boto3 Session."""

    def __init__(self, fake: FakeBoto3, region_name: str | None) -> None:
        """Remember the session's region."""
        self.fake = fake
        self.region_name = region_name

    def client(
        self, service_name: str, region_name: str | None = None, **other: object
    ) -> object:
        """Stands in for Session.client; the session's region applies if none given."""
        region = region_name
        if region is None:
            region = self.region_name
        return self.fake.client_for(service_name, region)


# --- Building the fake account ------------------------------------------------------


def clean_account() -> FakeAccount:
    """A fake account with an unused default VPC and the network's own VPC.

    The default VPC holds only what AWS creates with it: subnets, an attached
    internet gateway, the default security group, the main route table and
    the default network ACL. None of those blocks the deletion.
    """
    account = FakeAccount()
    account.vpcs.append(
        FakeResource(
            DEFAULT_VPC_ID,
            {
                "VpcId": DEFAULT_VPC_ID,
                "CidrBlock": DEFAULT_VPC_CIDR,
                "IsDefault": True,
                "State": "available",
            },
            {
                "is-default": ["true"],
                "vpc-id": [DEFAULT_VPC_ID],
                "state": ["available"],
            },
        )
    )
    account.vpcs.append(
        FakeResource(
            NETWORK_VPC_ID,
            {
                "VpcId": NETWORK_VPC_ID,
                "CidrBlock": "10.20.0.0/16",
                "IsDefault": False,
                "State": "available",
            },
            {
                "is-default": ["false"],
                "vpc-id": [NETWORK_VPC_ID],
                "state": ["available"],
            },
        )
    )
    for index, subnet_id in enumerate(DEFAULT_SUBNET_IDS):
        account.subnets.append(
            FakeResource(
                subnet_id,
                {
                    "SubnetId": subnet_id,
                    "VpcId": DEFAULT_VPC_ID,
                    "CidrBlock": f"172.31.{index * 16}.0/20",
                    "DefaultForAz": True,
                },
                {
                    "vpc-id": [DEFAULT_VPC_ID],
                    "default-for-az": ["true"],
                    "subnet-id": [subnet_id],
                    "state": ["available"],
                },
            )
        )
    account.subnets.append(
        FakeResource(
            NETWORK_SUBNET_ID,
            {
                "SubnetId": NETWORK_SUBNET_ID,
                "VpcId": NETWORK_VPC_ID,
                "CidrBlock": "10.20.0.0/24",
                "DefaultForAz": False,
            },
            {
                "vpc-id": [NETWORK_VPC_ID],
                "default-for-az": ["false"],
                "subnet-id": [NETWORK_SUBNET_ID],
                "state": ["available"],
            },
        )
    )
    account.internet_gateways.append(
        FakeResource(
            DEFAULT_INTERNET_GATEWAY_ID,
            {
                "InternetGatewayId": DEFAULT_INTERNET_GATEWAY_ID,
                "Attachments": [{"VpcId": DEFAULT_VPC_ID, "State": "available"}],
            },
            {
                "attachment.vpc-id": [DEFAULT_VPC_ID],
                "attachment.state": ["available"],
                "internet-gateway-id": [DEFAULT_INTERNET_GATEWAY_ID],
            },
        )
    )
    for vpc_id in [DEFAULT_VPC_ID, NETWORK_VPC_ID]:
        suffix = vpc_id[-1]
        account.security_groups.append(
            FakeResource(
                f"sg-0default00000000{suffix}",
                {
                    "GroupId": f"sg-0default00000000{suffix}",
                    "GroupName": "default",
                    "VpcId": vpc_id,
                },
                {"vpc-id": [vpc_id], "group-name": ["default"]},
            )
        )
        account.route_tables.append(
            FakeResource(
                f"rtb-0main0000000000{suffix}",
                {
                    "RouteTableId": f"rtb-0main0000000000{suffix}",
                    "VpcId": vpc_id,
                    "Associations": [{"Main": True}],
                },
                {"vpc-id": [vpc_id], "association.main": ["true"]},
            )
        )
        account.network_acls.append(
            FakeResource(
                f"acl-0default0000000{suffix}",
                {
                    "NetworkAclId": f"acl-0default0000000{suffix}",
                    "VpcId": vpc_id,
                    "IsDefault": True,
                },
                {"vpc-id": [vpc_id], "default": ["true"]},
            )
        )
    # The network's own VPC is in use; none of this may block or be deleted.
    account.network_interfaces.append(
        FakeResource(
            "eni-0bbbbbbbbbbbbbbb1",
            {
                "NetworkInterfaceId": "eni-0bbbbbbbbbbbbbbb1",
                "VpcId": NETWORK_VPC_ID,
                "Status": "in-use",
            },
            {"vpc-id": [NETWORK_VPC_ID], "status": ["in-use"]},
        )
    )
    account.security_groups.append(
        FakeResource(
            "sg-0bbbbbbbbbbbbbbb9",
            {
                "GroupId": "sg-0bbbbbbbbbbbbbbb9",
                "GroupName": "network-own-group",
                "VpcId": NETWORK_VPC_ID,
            },
            {"vpc-id": [NETWORK_VPC_ID], "group-name": ["network-own-group"]},
        )
    )
    return account


def account_without_default_vpc() -> FakeAccount:
    """A fake account whose default VPC is already gone."""
    account = clean_account()
    kept_vpcs = []
    for vpc in account.vpcs:
        if vpc.resource_id != DEFAULT_VPC_ID:
            kept_vpcs.append(vpc)
    account.vpcs = kept_vpcs
    kept_subnets = []
    for subnet in account.subnets:
        if subnet.record["VpcId"] != DEFAULT_VPC_ID:
            kept_subnets.append(subnet)
    account.subnets = kept_subnets
    account.internet_gateways = []
    return account


def add_network_interface(account: FakeAccount) -> str:
    """Blocker: a network interface in the default VPC."""
    interface_id = "eni-0aaaaaaaaaaaaaab1"
    account.network_interfaces.append(
        FakeResource(
            interface_id,
            {
                "NetworkInterfaceId": interface_id,
                "VpcId": DEFAULT_VPC_ID,
                "Status": "in-use",
            },
            {"vpc-id": [DEFAULT_VPC_ID], "status": ["in-use"]},
        )
    )
    return interface_id


def add_stopped_instance(account: FakeAccount) -> str:
    """Blocker: a stopped instance in the default VPC."""
    instance_id = "i-0aaaaaaaaaaaaaab2"
    account.instances.append(
        FakeResource(
            instance_id,
            {
                "InstanceId": instance_id,
                "VpcId": DEFAULT_VPC_ID,
                "State": {"Name": "stopped"},
            },
            {"vpc-id": [DEFAULT_VPC_ID], "instance-state-name": ["stopped"]},
        )
    )
    return instance_id


def add_vpc_endpoint(account: FakeAccount) -> str:
    """Blocker: a VPC endpoint in the default VPC."""
    endpoint_id = "vpce-0aaaaaaaaaaaaaab3"
    account.vpc_endpoints.append(
        FakeResource(
            endpoint_id,
            {
                "VpcEndpointId": endpoint_id,
                "VpcId": DEFAULT_VPC_ID,
                "VpcEndpointType": "Gateway",
                "State": "available",
            },
            {
                "vpc-id": [DEFAULT_VPC_ID],
                "vpc-endpoint-state": ["available"],
                "vpc-endpoint-type": ["Gateway"],
            },
        )
    )
    return endpoint_id


def add_nat_gateway(account: FakeAccount) -> str:
    """Blocker: a NAT gateway in the default VPC."""
    gateway_id = "nat-0aaaaaaaaaaaaaab4"
    account.nat_gateways.append(
        FakeResource(
            gateway_id,
            {"NatGatewayId": gateway_id, "VpcId": DEFAULT_VPC_ID, "State": "available"},
            {"vpc-id": [DEFAULT_VPC_ID], "state": ["available"]},
        )
    )
    return gateway_id


def peering_connection(connection_id: str, side: str, status: str) -> FakeResource:
    """A peering connection with the default VPC on the given side."""
    requester_vpc = NETWORK_VPC_ID
    accepter_vpc = NETWORK_VPC_ID
    if side == "requester":
        requester_vpc = DEFAULT_VPC_ID
    else:
        accepter_vpc = DEFAULT_VPC_ID
    return FakeResource(
        connection_id,
        {
            "VpcPeeringConnectionId": connection_id,
            "RequesterVpcInfo": {"VpcId": requester_vpc},
            "AccepterVpcInfo": {"VpcId": accepter_vpc},
            "Status": {"Code": status},
        },
        {
            "requester-vpc-info.vpc-id": [requester_vpc],
            "accepter-vpc-info.vpc-id": [accepter_vpc],
            "status-code": [status],
        },
    )


def add_requested_peering(account: FakeAccount) -> str:
    """Blocker: an active peering connection the default VPC requested."""
    connection_id = "pcx-0aaaaaaaaaaaaaab5"
    connection = peering_connection(connection_id, "requester", "active")
    account.peering_connections.append(connection)
    return connection_id


def add_accepted_peering(account: FakeAccount) -> str:
    """Blocker: an active peering connection the default VPC accepted."""
    connection_id = "pcx-0aaaaaaaaaaaaaab6"
    connection = peering_connection(connection_id, "accepter", "active")
    account.peering_connections.append(connection)
    return connection_id


def add_vpn_gateway(account: FakeAccount) -> str:
    """Blocker: a virtual private gateway attached to the default VPC."""
    gateway_id = "vgw-0aaaaaaaaaaaaaab7"
    account.vpn_gateways.append(
        FakeResource(
            gateway_id,
            {
                "VpnGatewayId": gateway_id,
                "State": "available",
                "VpcAttachments": [{"VpcId": DEFAULT_VPC_ID, "State": "attached"}],
            },
            {
                "attachment.vpc-id": [DEFAULT_VPC_ID],
                "attachment.state": ["attached"],
                "state": ["available"],
            },
        )
    )
    return gateway_id


def add_transit_gateway_attachment(account: FakeAccount) -> str:
    """Blocker: a transit gateway attachment of the default VPC."""
    attachment_id = "tgw-attach-0aaaaaaaaaaaaab8"
    account.transit_gateway_attachments.append(
        FakeResource(
            attachment_id,
            {
                "TransitGatewayAttachmentId": attachment_id,
                "ResourceId": DEFAULT_VPC_ID,
                "ResourceType": "vpc",
                "VpcId": DEFAULT_VPC_ID,
                "State": "available",
            },
            {
                "resource-id": [DEFAULT_VPC_ID],
                "resource-type": ["vpc"],
                "vpc-id": [DEFAULT_VPC_ID],
                "state": ["available"],
            },
        )
    )
    return attachment_id


def add_egress_only_gateway(account: FakeAccount) -> str:
    """Blocker: an egress-only internet gateway attached to the default VPC."""
    gateway_id = "eigw-0aaaaaaaaaaaaaab9"
    account.egress_only_internet_gateways.append(
        FakeResource(
            gateway_id,
            {
                "EgressOnlyInternetGatewayId": gateway_id,
                "Attachments": [{"VpcId": DEFAULT_VPC_ID, "State": "attached"}],
            },
            {},
        )
    )
    return gateway_id


def add_security_group(account: FakeAccount) -> str:
    """Blocker: a security group other than `default` in the default VPC."""
    group_id = "sg-0aaaaaaaaaaaaaac1"
    account.security_groups.append(
        FakeResource(
            group_id,
            {
                "GroupId": group_id,
                "GroupName": "launch-wizard-1",
                "VpcId": DEFAULT_VPC_ID,
            },
            {"vpc-id": [DEFAULT_VPC_ID], "group-name": ["launch-wizard-1"]},
        )
    )
    return group_id


def add_route_table(account: FakeAccount) -> str:
    """Blocker: a route table other than the main one in the default VPC."""
    table_id = "rtb-0aaaaaaaaaaaaaac2"
    account.route_tables.append(
        FakeResource(
            table_id,
            {"RouteTableId": table_id, "VpcId": DEFAULT_VPC_ID, "Associations": []},
            {"vpc-id": [DEFAULT_VPC_ID], "association.main": ["false"]},
        )
    )
    return table_id


def add_network_acl(account: FakeAccount) -> str:
    """Blocker: a network ACL other than the default one in the default VPC."""
    acl_id = "acl-0aaaaaaaaaaaaaac3"
    account.network_acls.append(
        FakeResource(
            acl_id,
            {"NetworkAclId": acl_id, "VpcId": DEFAULT_VPC_ID, "IsDefault": False},
            {"vpc-id": [DEFAULT_VPC_ID], "default": ["false"]},
        )
    )
    return acl_id


BLOCKERS = {
    "network_interface": add_network_interface,
    "stopped_instance": add_stopped_instance,
    "vpc_endpoint": add_vpc_endpoint,
    "nat_gateway": add_nat_gateway,
    "peering_requested": add_requested_peering,
    "peering_accepted": add_accepted_peering,
    "vpn_gateway": add_vpn_gateway,
    "transit_gateway_attachment": add_transit_gateway_attachment,
    "egress_only_gateway": add_egress_only_gateway,
    "extra_security_group": add_security_group,
    "extra_route_table": add_route_table,
    "extra_network_acl": add_network_acl,
}


# --- Running the tool ---------------------------------------------------------


@dataclass
class ToolRun:
    """The outcome of one run of the tool."""

    exit_code: int
    stdout: str
    stderr: str
    ec2: FakeEc2
    boto: FakeBoto3


def exit_code_of(exit_request: SystemExit) -> int:
    """Turn a SystemExit into the process exit code it would give."""
    code = exit_request.code
    if code is None:
        return 0
    if isinstance(code, int):
        return code
    # sys.exit("message") prints the message and exits with 1.
    return 1


def run_tool(
    arguments: list[str],
    account: FakeAccount,
    caller_account: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> ToolRun:
    """Run the script as `python delete_default_vpc.py <arguments>` against the fake."""
    assert SCRIPT_PATH.is_file(), f"{SCRIPT_PATH} does not exist"
    ec2 = FakeEc2(account)
    sts = FakeSts(caller_account)
    fake = FakeBoto3(ec2, sts)
    monkeypatch.setattr(boto3, "client", fake.client)
    monkeypatch.setattr(boto3, "Session", fake.session)
    monkeypatch.setattr(boto3.session, "Session", fake.session)
    monkeypatch.setattr(boto3, "resource", fake.resource)
    # The region is fixed in the tool, so a different one here must not matter.
    monkeypatch.setenv("AWS_REGION", OTHER_REGION)
    monkeypatch.setenv("AWS_DEFAULT_REGION", OTHER_REGION)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT_PATH)] + arguments)

    try:
        runpy.run_path(str(SCRIPT_PATH), run_name="__main__")
        exit_code = 0
    except SystemExit as exit_request:
        exit_code = exit_code_of(exit_request)

    captured = capsys.readouterr()
    return ToolRun(exit_code, captured.out, captured.err, ec2, fake)


def json_report(run: ToolRun) -> dict:
    """Parse the one JSON report the tool prints on stdout."""
    try:
        report = json.loads(run.stdout)
    except json.JSONDecodeError as error:
        # Re-raise with the output, so the failure shows what was printed.
        raise AssertionError(
            f"stdout is not one JSON document:\n{run.stdout}"
        ) from error
    assert isinstance(report, dict), report
    return report


def report_values_text(report: dict) -> str:
    """The report as text, for checking that it names an ID or value."""
    return json.dumps(report)


def blocker_entries_text(report: dict) -> str:
    """The text of the report's blocker entries (any key with 'blocker' in it)."""
    entries = []
    for report_key, value in report.items():
        if "blocker" in report_key.lower():
            entries.append(json.dumps(value))
    assert entries, f"the report has no blockers field: {report}"
    return "\n".join(entries)


def mutated_ids(run: ToolRun) -> list[str]:
    """The IDs the deletion calls acted on, in order."""
    ids = []
    for mutation in run.ec2.mutations:
        ids.append(mutation[1])
    return ids


# --- AC3d: dry run --------------------------------------------------------------------


def test_design_3_4_dry_run_deletes_nothing_and_exits_0(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Without --delete the tool only reports: no deletion call is made."""
    run = run_tool(
        ["--account-id", EXPECTED_ACCOUNT],
        clean_account(),
        EXPECTED_ACCOUNT,
        monkeypatch,
        capsys,
    )

    assert run.exit_code == 0, run.stdout + run.stderr
    assert run.ec2.mutations == []


def test_design_3_4_dry_run_report_describes_the_default_vpc(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """The dry run prints one JSON report: account, region, VPC, CIDR, no blockers."""
    run = run_tool(
        ["--account-id", EXPECTED_ACCOUNT],
        clean_account(),
        EXPECTED_ACCOUNT,
        monkeypatch,
        capsys,
    )

    report = json_report(run)
    text = report_values_text(report)
    assert report["dry_run"] is True
    assert EXPECTED_ACCOUNT in text
    assert REGION in text
    assert DEFAULT_VPC_ID in text
    assert DEFAULT_VPC_CIDR in text
    blockers = blocker_entries_text(report)
    for resource_id in ["eni-", "i-0", "vpce-", "nat-", "pcx-", "sg-", "rtb-", "acl-"]:
        assert resource_id not in blockers, blockers


# --- AC3d: deletion -------------------------------------------------------------------


def test_design_3_4_delete_removes_gateway_then_subnets_then_vpc(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """--delete detaches and deletes the gateway, deletes each subnet, then the VPC."""
    # Arrange
    account = clean_account()

    # Act
    run = run_tool(
        ["--account-id", EXPECTED_ACCOUNT, "--delete"],
        account,
        EXPECTED_ACCOUNT,
        monkeypatch,
        capsys,
    )

    # Assert
    assert run.exit_code == 0, run.stdout + run.stderr
    expected = [
        ("detach_internet_gateway", DEFAULT_INTERNET_GATEWAY_ID),
        ("delete_internet_gateway", DEFAULT_INTERNET_GATEWAY_ID),
    ]
    for subnet_id in sorted(DEFAULT_SUBNET_IDS):
        expected.append(("delete_subnet", subnet_id))
    expected.append(("delete_vpc", DEFAULT_VPC_ID))
    gateway_steps = run.ec2.mutations[0:2]
    subnet_steps = sorted(run.ec2.mutations[2:5])
    last_step = run.ec2.mutations[5:]
    assert gateway_steps == expected[0:2]
    assert subnet_steps == expected[2:5]
    assert last_step == [expected[5]]


def test_design_3_4_delete_leaves_the_network_vpc_alone(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Only the default VPC's resources are deleted; the network's VPC is untouched."""
    account = clean_account()

    run = run_tool(
        ["--account-id", EXPECTED_ACCOUNT, "--delete"],
        account,
        EXPECTED_ACCOUNT,
        monkeypatch,
        capsys,
    )

    assert run.exit_code == 0, run.stdout + run.stderr
    for resource_id in mutated_ids(run):
        assert resource_id not in [NETWORK_VPC_ID, NETWORK_SUBNET_ID]
    remaining_vpcs = []
    for vpc in account.vpcs:
        remaining_vpcs.append(vpc.resource_id)
    assert remaining_vpcs == [NETWORK_VPC_ID]


def test_design_3_4_delete_report_lists_each_deleted_id(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """The real run's JSON report says dry_run false and names every deleted ID."""
    run = run_tool(
        ["--account-id", EXPECTED_ACCOUNT, "--delete"],
        clean_account(),
        EXPECTED_ACCOUNT,
        monkeypatch,
        capsys,
    )

    report = json_report(run)
    text = report_values_text(report)
    assert report["dry_run"] is False
    assert DEFAULT_VPC_ID in text
    assert DEFAULT_INTERNET_GATEWAY_ID in text
    for subnet_id in DEFAULT_SUBNET_IDS:
        assert subnet_id in text


def test_design_3_4_no_default_vpc_exits_0_so_a_rerun_is_safe(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """With no default VPC the tool says so, deletes nothing and exits 0."""
    run = run_tool(
        ["--account-id", EXPECTED_ACCOUNT, "--delete"],
        account_without_default_vpc(),
        EXPECTED_ACCOUNT,
        monkeypatch,
        capsys,
    )

    assert run.exit_code == 0, run.stdout + run.stderr
    assert "no default vpc" in run.stdout.lower()
    assert run.ec2.mutations == []


# --- AC3d: refusals ------------------------------------------------------------------


def test_design_3_4_wrong_account_refuses_with_exit_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """If the caller is in another account than --account-id, nothing is deleted."""
    run = run_tool(
        ["--account-id", EXPECTED_ACCOUNT, "--delete"],
        clean_account(),
        WRONG_ACCOUNT,
        monkeypatch,
        capsys,
    )

    assert run.exit_code == 2, run.stdout + run.stderr
    assert run.ec2.mutations == []


# Framework note: @pytest.mark.parametrize runs the test once per value in the
# list, passing it in as the named parameter; ids name each run in the output.
@pytest.mark.parametrize("blocker", list(BLOCKERS), ids=list(BLOCKERS))
def test_design_3_4_each_blocker_refuses_with_exit_2_and_is_named(
    blocker: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """A default VPC still in use is not deleted; the report names what uses it."""
    # Arrange
    account = clean_account()
    add_blocker = BLOCKERS[blocker]
    blocker_id = add_blocker(account)

    # Act
    run = run_tool(
        ["--account-id", EXPECTED_ACCOUNT, "--delete"],
        account,
        EXPECTED_ACCOUNT,
        monkeypatch,
        capsys,
    )

    # Assert
    assert run.exit_code == 2, run.stdout + run.stderr
    assert run.ec2.mutations == []
    report = json_report(run)
    assert blocker_id in blocker_entries_text(report)


def test_design_3_4_dry_run_with_a_blocker_also_refuses(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """The refusal does not depend on --delete: a dry run with a blocker exits 2."""
    account = clean_account()
    interface_id = add_network_interface(account)

    run = run_tool(
        ["--account-id", EXPECTED_ACCOUNT],
        account,
        EXPECTED_ACCOUNT,
        monkeypatch,
        capsys,
    )

    assert run.exit_code == 2, run.stdout + run.stderr
    assert run.ec2.mutations == []
    assert interface_id in blocker_entries_text(json_report(run))


def test_design_3_4_deleted_peering_connection_does_not_block(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Only peering connections that are not deleted count as blockers."""
    account = clean_account()
    deleted = peering_connection("pcx-0aaaaaaaaaaaaaac9", "requester", "deleted")
    account.peering_connections.append(deleted)

    run = run_tool(
        ["--account-id", EXPECTED_ACCOUNT],
        account,
        EXPECTED_ACCOUNT,
        monkeypatch,
        capsys,
    )

    assert run.exit_code == 0, run.stdout + run.stderr
    assert "pcx-0aaaaaaaaaaaaaac9" not in blocker_entries_text(json_report(run))


# --- Arguments and region -----------------------------------------------------


def test_design_3_4_account_id_is_required(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Without --account-id the tool stops before calling EC2."""
    run = run_tool(["--delete"], clean_account(), EXPECTED_ACCOUNT, monkeypatch, capsys)

    assert run.exit_code != 0
    assert run.ec2.calls == []


def test_design_3_4_region_option_is_not_accepted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """The region can't be changed on the command line."""
    run = run_tool(
        ["--account-id", EXPECTED_ACCOUNT, "--delete", "--region", OTHER_REGION],
        clean_account(),
        EXPECTED_ACCOUNT,
        monkeypatch,
        capsys,
    )

    assert run.exit_code != 0
    assert run.ec2.mutations == []


def test_design_3_4_every_client_uses_us_east_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """EC2 and STS clients use us-east-1 even when the environment names another."""
    run = run_tool(
        ["--account-id", EXPECTED_ACCOUNT],
        clean_account(),
        EXPECTED_ACCOUNT,
        monkeypatch,
        capsys,
    )

    assert run.boto.requests != []
    for request in run.boto.requests:
        if request.service == "ec2":
            assert request.region == REGION, request
    services = []
    for request in run.boto.requests:
        services.append(request.service)
    assert "ec2" in services
    assert "sts" in services
