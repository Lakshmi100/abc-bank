"""Manual ABC-5 checks, recorded as skipped tests so they show in every run.

These cases are checked by the reviewer against the pull request. The skip
reason says what to check.
Test names carry the test-plan case ID (docs/stories/ABC-5/test-plan.md).
"""

import pytest

BUCKET_SOURCES_REASON = (
    "manual (AC3): for each AWS-owned bucket in the endpoint policy "
    "(al2023-repos-us-east-1-de612dc2, amazon-ssm-us-east-1, aws-ssm-us-east-1), "
    "open the AWS documentation page design 3.2 cites and check the name appears "
    "there for us-east-1, under AL2023 package repositories or SSM Agent. No "
    "bucket may lack a citation in network.tf and the PR."
)
DEFAULT_VPC_RECORD_REASON = (
    "manual (AC3d): the PR and docs/stories/ABC-5/first-run.log record the one-off "
    "deletion of the default VPC in us-east-1: when, by which role (Administrator), "
    "the tool's dry-run and real-run JSON reports, and what was removed with it "
    "(its subnets and internet gateway)."
)
PRICING_REASON = (
    "manual (AC6): the PR lists each resource type the story creates (VPC, subnet, "
    "route table and association, default route table, default security group, "
    "default network ACL, S3 gateway endpoint) with its AWS pricing (link or "
    "quoted line), and none is billed by the hour."
)
MONTHLY_COST_REASON = (
    "manual (AC8a): the PR states the network's monthly cost as $0, because no "
    "resource here is billed."
)


def test_tc15_each_aws_owned_bucket_appears_on_its_cited_aws_page() -> None:
    """Each AWS-owned bucket is on the AWS page the design cites for it."""
    pytest.skip(BUCKET_SOURCES_REASON)


def test_tc29_default_vpc_deletion_is_recorded_in_the_pr() -> None:
    """The PR and run log record the one-off deletion of the default VPC."""
    pytest.skip(DEFAULT_VPC_RECORD_REASON)


def test_tc36_pr_lists_each_resource_type_with_its_pricing() -> None:
    """The PR lists each resource type with its pricing; none is hourly."""
    pytest.skip(PRICING_REASON)


def test_tc45_pr_states_the_network_costs_nothing_a_month() -> None:
    """The PR states the network's monthly cost: $0."""
    pytest.skip(MONTHLY_COST_REASON)
