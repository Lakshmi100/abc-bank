"""Delete the account's default VPC in us-east-1, once, with guards (ABC-5 design 3.4).

Run as Administrator (fnd-abc-bank-admin), first without --delete (a dry run),
then with it:

    python infra/scripts/delete_default_vpc.py --account-id <account ID>
    python infra/scripts/delete_default_vpc.py --account-id <account ID> --delete

The tool refuses, deleting nothing and exiting 2, when the caller is in
another account than --account-id or when anything still uses the default
VPC (a blocker). Otherwise it detaches and deletes each internet gateway,
deletes each subnet and then the VPC; AWS removes the default security group,
network ACL and main route table with it. With no default VPC it says so and
exits 0, so a re-run is safe. The region is fixed to us-east-1.

It prints one JSON report on stdout. To undo, an Administrator runs
`aws ec2 create-default-vpc`, which makes a new default VPC with new IDs.
"""

import argparse
import json
import sys

import boto3
from botocore.exceptions import ClientError

REGION = "us-east-1"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2

# Peering connections in this state no longer link the VPC to anything.
DELETED_PEERING_STATUS = "deleted"
DEFAULT_SECURITY_GROUP_NAME = "default"


def parse_arguments(arguments: list[str]) -> argparse.Namespace:
    """Read the command line; argparse exits 2 on a missing or unknown option."""
    parser = argparse.ArgumentParser(
        description=(
            "Delete the default VPC in us-east-1. Without --delete this is a "
            "dry run that only reports."
        ),
        # Without this, a shortened option such as --del would also be accepted.
        allow_abbrev=False,
    )
    parser.add_argument(
        "--account-id",
        required=True,
        help="The 12-digit ID of the account the caller must be in.",
    )
    parser.add_argument(
        "--delete",
        action="store_true",
        help="Really delete. Without it nothing is changed.",
    )
    return parser.parse_args(arguments)


def describe_all(
    ec2_client: object,
    operation: str,
    result_key: str,
    filters: list[dict],
    filter_parameter: str = "Filters",
) -> list[dict]:
    """Return every record of a paginated EC2 describe call."""
    paginator = ec2_client.get_paginator(operation)
    parameters = {}
    if filters:
        parameters[filter_parameter] = filters
    # Style exception: section 4 (**dict unpacking). The filter parameter's
    # name differs between calls (describe_nat_gateways uses Filter), and is
    # left out when there are no filters.
    pages = paginator.paginate(**parameters)
    records = []
    for page in pages:
        records.extend(page.get(result_key, []))
    return records


def vpc_filter(vpc_id: str) -> list[dict]:
    """An EC2 filter that selects the records of one VPC."""
    return [{"Name": "vpc-id", "Values": [vpc_id]}]


def blocker(kind: str, resource_id: str) -> dict:
    """One thing that stops the deletion, as it appears in the report."""
    return {"type": kind, "id": resource_id}


def network_interface_blockers(ec2_client: object, vpc_id: str) -> list[dict]:
    """Network interfaces: these cover instances, RDS, Lambda, load balancers, etc."""
    interfaces = describe_all(
        ec2_client,
        "describe_network_interfaces",
        "NetworkInterfaces",
        vpc_filter(vpc_id),
    )
    found = []
    for interface in interfaces:
        found.append(blocker("network_interface", interface["NetworkInterfaceId"]))
    return found


def instance_blockers(ec2_client: object, vpc_id: str) -> list[dict]:
    """Instances in any state, stopped ones included."""
    reservations = describe_all(
        ec2_client, "describe_instances", "Reservations", vpc_filter(vpc_id)
    )
    found = []
    for reservation in reservations:
        for instance in reservation.get("Instances", []):
            found.append(blocker("instance", instance["InstanceId"]))
    return found


def vpc_endpoint_blockers(ec2_client: object, vpc_id: str) -> list[dict]:
    """VPC endpoints of any type."""
    endpoints = describe_all(
        ec2_client, "describe_vpc_endpoints", "VpcEndpoints", vpc_filter(vpc_id)
    )
    found = []
    for endpoint in endpoints:
        found.append(blocker("vpc_endpoint", endpoint["VpcEndpointId"]))
    return found


def nat_gateway_blockers(ec2_client: object, vpc_id: str) -> list[dict]:
    """NAT gateways."""
    gateways = describe_all(
        ec2_client,
        "describe_nat_gateways",
        "NatGateways",
        vpc_filter(vpc_id),
        filter_parameter="Filter",
    )
    found = []
    for gateway in gateways:
        found.append(blocker("nat_gateway", gateway["NatGatewayId"]))
    return found


def peering_blockers(ec2_client: object, vpc_id: str) -> list[dict]:
    """Peering connections on either side of the VPC that are not deleted."""
    found = []
    seen_ids = []
    for side_filter in ["requester-vpc-info.vpc-id", "accepter-vpc-info.vpc-id"]:
        connections = describe_all(
            ec2_client,
            "describe_vpc_peering_connections",
            "VpcPeeringConnections",
            [{"Name": side_filter, "Values": [vpc_id]}],
        )
        for connection in connections:
            connection_id = connection["VpcPeeringConnectionId"]
            status = connection.get("Status", {})
            if status.get("Code") == DELETED_PEERING_STATUS:
                continue
            if connection_id in seen_ids:
                continue
            seen_ids.append(connection_id)
            found.append(blocker("vpc_peering_connection", connection_id))
    return found


def vpn_gateway_blockers(ec2_client: object, vpc_id: str) -> list[dict]:
    """Virtual private gateways attached to the VPC."""
    # describe_vpn_gateways has no paginator; it returns everything at once.
    response = ec2_client.describe_vpn_gateways(
        Filters=[{"Name": "attachment.vpc-id", "Values": [vpc_id]}]
    )
    found = []
    for gateway in response.get("VpnGateways", []):
        found.append(blocker("vpn_gateway", gateway["VpnGatewayId"]))
    return found


def transit_gateway_blockers(ec2_client: object, vpc_id: str) -> list[dict]:
    """Transit gateway attachments of the VPC."""
    attachments = describe_all(
        ec2_client,
        "describe_transit_gateway_attachments",
        "TransitGatewayAttachments",
        [
            {"Name": "resource-type", "Values": ["vpc"]},
            {"Name": "resource-id", "Values": [vpc_id]},
        ],
    )
    found = []
    for attachment in attachments:
        attachment_id = attachment["TransitGatewayAttachmentId"]
        found.append(blocker("transit_gateway_attachment", attachment_id))
    return found


def egress_only_gateway_blockers(ec2_client: object, vpc_id: str) -> list[dict]:
    """Egress-only internet gateways attached to the VPC."""
    # EC2 has no VPC filter for these, so every gateway is read and checked here.
    gateways = describe_all(
        ec2_client,
        "describe_egress_only_internet_gateways",
        "EgressOnlyInternetGateways",
        [],
    )
    found = []
    for gateway in gateways:
        for attachment in gateway.get("Attachments", []):
            if attachment.get("VpcId") == vpc_id:
                gateway_id = gateway["EgressOnlyInternetGatewayId"]
                found.append(blocker("egress_only_internet_gateway", gateway_id))
    return found


def security_group_blockers(ec2_client: object, vpc_id: str) -> list[dict]:
    """Security groups other than the VPC's own default group."""
    groups = describe_all(
        ec2_client, "describe_security_groups", "SecurityGroups", vpc_filter(vpc_id)
    )
    found = []
    for group in groups:
        if group.get("GroupName") != DEFAULT_SECURITY_GROUP_NAME:
            found.append(blocker("security_group", group["GroupId"]))
    return found


def is_main_route_table(route_table: dict) -> bool:
    """Say whether a route table is the VPC's main one."""
    for association in route_table.get("Associations", []):
        if association.get("Main") is True:
            return True
    return False


def route_table_blockers(ec2_client: object, vpc_id: str) -> list[dict]:
    """Route tables other than the main one."""
    tables = describe_all(
        ec2_client, "describe_route_tables", "RouteTables", vpc_filter(vpc_id)
    )
    found = []
    for table in tables:
        if not is_main_route_table(table):
            found.append(blocker("route_table", table["RouteTableId"]))
    return found


def network_acl_blockers(ec2_client: object, vpc_id: str) -> list[dict]:
    """Network ACLs other than the default one."""
    network_acls = describe_all(
        ec2_client, "describe_network_acls", "NetworkAcls", vpc_filter(vpc_id)
    )
    found = []
    for network_acl in network_acls:
        if network_acl.get("IsDefault") is not True:
            found.append(blocker("network_acl", network_acl["NetworkAclId"]))
    return found


def find_blockers(ec2_client: object, vpc_id: str) -> list[dict]:
    """Return everything that still uses the VPC (design 3.4)."""
    blockers = []
    blockers.extend(network_interface_blockers(ec2_client, vpc_id))
    blockers.extend(instance_blockers(ec2_client, vpc_id))
    blockers.extend(vpc_endpoint_blockers(ec2_client, vpc_id))
    blockers.extend(nat_gateway_blockers(ec2_client, vpc_id))
    blockers.extend(peering_blockers(ec2_client, vpc_id))
    blockers.extend(vpn_gateway_blockers(ec2_client, vpc_id))
    blockers.extend(transit_gateway_blockers(ec2_client, vpc_id))
    blockers.extend(egress_only_gateway_blockers(ec2_client, vpc_id))
    blockers.extend(security_group_blockers(ec2_client, vpc_id))
    blockers.extend(route_table_blockers(ec2_client, vpc_id))
    blockers.extend(network_acl_blockers(ec2_client, vpc_id))
    return blockers


def find_default_vpc(ec2_client: object) -> dict | None:
    """Return the region's default VPC, or None if there is none."""
    vpcs = describe_all(
        ec2_client,
        "describe_vpcs",
        "Vpcs",
        [{"Name": "is-default", "Values": ["true"]}],
    )
    if not vpcs:
        return None
    return vpcs[0]


def internet_gateway_ids(ec2_client: object, vpc_id: str) -> list[str]:
    """Return the IDs of the internet gateways attached to the VPC, sorted."""
    gateways = describe_all(
        ec2_client,
        "describe_internet_gateways",
        "InternetGateways",
        [{"Name": "attachment.vpc-id", "Values": [vpc_id]}],
    )
    gateway_ids = []
    for gateway in gateways:
        gateway_ids.append(gateway["InternetGatewayId"])
    return sorted(gateway_ids)


def subnet_ids(ec2_client: object, vpc_id: str) -> list[str]:
    """Return the IDs of the VPC's subnets, sorted."""
    subnets = describe_all(
        ec2_client, "describe_subnets", "Subnets", vpc_filter(vpc_id)
    )
    found_ids = []
    for subnet in subnets:
        found_ids.append(subnet["SubnetId"])
    return sorted(found_ids)


def new_report(expected_account: str, is_dry_run: bool) -> dict:
    """Start the JSON report with every field present."""
    return {
        "expected_account": expected_account,
        "account": None,
        "region": REGION,
        "dry_run": is_dry_run,
        "vpc_id": None,
        "cidr": None,
        "blockers": [],
        "internet_gateways": [],
        "subnets": [],
        "deleted": [],
        "message": "",
    }


def print_report(report: dict) -> None:
    """Print the one JSON report on stdout."""
    report_text = json.dumps(report, indent=2)
    print(report_text)


def delete_default_vpc(
    ec2_client: object,
    vpc_id: str,
    gateway_ids: list[str],
    subnets: list[str],
    deleted: list[dict],
) -> None:
    """Delete the gateways, then the subnets, then the VPC, adding each to `deleted`.

    The order is AWS's: a VPC can't be deleted while a subnet or an attached
    gateway remains, and a gateway can't be deleted while it is attached.
    Each deletion is added as it happens, so a failure part way still shows
    what was already removed.
    """
    for gateway_id in gateway_ids:
        ec2_client.detach_internet_gateway(InternetGatewayId=gateway_id, VpcId=vpc_id)
        ec2_client.delete_internet_gateway(InternetGatewayId=gateway_id)
        deleted.append({"type": "internet_gateway", "id": gateway_id})
    for subnet_id in subnets:
        ec2_client.delete_subnet(SubnetId=subnet_id)
        deleted.append({"type": "subnet", "id": subnet_id})
    ec2_client.delete_vpc(VpcId=vpc_id)
    deleted.append({"type": "vpc", "id": vpc_id})


def run(arguments: list[str]) -> int:
    """Run the tool and return its exit code."""
    options = parse_arguments(arguments)
    is_dry_run = not options.delete
    report = new_report(options.account_id, is_dry_run)

    # The region is fixed, whatever AWS_REGION or the profile says.
    sts_client = boto3.client("sts", region_name=REGION)
    identity = sts_client.get_caller_identity()
    report["account"] = identity["Account"]
    if identity["Account"] != options.account_id:
        report["message"] = (
            f"refused: the caller is in account {identity['Account']}, "
            f"not {options.account_id}; nothing was deleted"
        )
        print_report(report)
        return EXIT_REFUSED

    ec2_client = boto3.client("ec2", region_name=REGION)
    vpc = find_default_vpc(ec2_client)
    if vpc is None:
        report["message"] = f"no default VPC in {REGION}; nothing to do"
        print_report(report)
        return EXIT_OK

    vpc_id = vpc["VpcId"]
    report["vpc_id"] = vpc_id
    report["cidr"] = vpc.get("CidrBlock")
    report["blockers"] = find_blockers(ec2_client, vpc_id)
    gateway_ids = internet_gateway_ids(ec2_client, vpc_id)
    subnets = subnet_ids(ec2_client, vpc_id)
    report["internet_gateways"] = gateway_ids
    report["subnets"] = subnets

    # A blocker refuses even a dry run, so the dry run shows the real outcome.
    if report["blockers"]:
        report["message"] = "refused: the default VPC is in use; nothing was deleted"
        print_report(report)
        return EXIT_REFUSED

    if is_dry_run:
        report["message"] = "dry run: nothing was deleted; run with --delete"
        print_report(report)
        return EXIT_OK

    try:
        delete_default_vpc(ec2_client, vpc_id, gateway_ids, subnets, report["deleted"])
    except ClientError as error:
        report["message"] = f"failed part way: {error}"
        print_report(report)
        return EXIT_FAILED

    report["message"] = f"deleted the default VPC {vpc_id}"
    print_report(report)
    return EXIT_OK


def main() -> None:
    """Command-line entry point."""
    # Copy the command line, leaving out the program name in position 0.
    arguments = list(sys.argv)
    arguments.pop(0)
    exit_code = run(arguments)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
