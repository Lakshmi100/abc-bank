"""Real-AWS checks of the ABC Bank Terraform state bucket (ABC-3).

Every test here is marked `aws` and is skipped unless ABC_RUN_AWS_TESTS=1
(see conftest.py). Terraform in the throwaway probe roots runs as the
engineering profile; bucket reads, version listing, restores and the IAM
simulator run as admin (design 3.6). Each test cleans up what it creates
through the fixtures in conftest.py. Nothing billable is created.
Test names carry the test-plan case ID (docs/stories/ABC-3/test-plan.md).
"""

import json
import secrets
import shutil
import subprocess
from pathlib import Path

import boto3
import botocore
import pytest
from aws_support import (
    ADMIN_PROFILE,
    ENGINEERING_PROBE_ROLE_NAME,
    OTHER_PROBE_ROLE_NAME,
    ProbeRoot,
    ProbeRoots,
    profile_environment,
    remove_probe_root,
    wait_for_object,
)
from botocore.config import Config
from botocore.exceptions import ClientError
from infra_support import (
    BOOTSTRAP_DIR,
    BOOTSTRAP_STATE_KEY,
    COST_TAGS,
    REGION,
    REPO_ROOT,
    SAMPLE_ROOT_STATE_KEY,
    STATE_BUCKET,
    describe_result,
    run_command,
    run_terraform,
)

# Framework note: assigning `pytestmark` applies the `aws` marker to every
# test in this module, so conftest.py skips them all unless opted in.
pytestmark = pytest.mark.aws

BUCKET_ARN = f"arn:aws:s3:::{STATE_BUCKET}"
BUCKET_OBJECTS_ARN = f"arn:aws:s3:::{STATE_BUCKET}/*"
BOOTSTRAP_STATE_ARN = f"arn:aws:s3:::{STATE_BUCKET}/{BOOTSTRAP_STATE_KEY}"
SAMPLE_ROOT_STATE_ARN = f"arn:aws:s3:::{STATE_BUCKET}/{SAMPLE_ROOT_STATE_KEY}"
STATE_ACTIONS = ["s3:GetObject", "s3:PutObject"]
LOCK_ERROR_TEXT = "Error acquiring the state lock"
PROBE_RESOURCE_ADDRESS = "terraform_data.probe"

SSO_ROLE_PATH = "/aws-reserved/sso.amazonaws.com/"
ADMINISTRATOR_PERMISSION_SET = "Administrator"
ENGINEERING_PERMISSION_SET = "ABCBankEngineering"
RECOVERY_ROLE_NAME = "OrganizationAccountAccessRole"

LOCK_HOLD_SECONDS = 30
LOCK_APPEAR_TIMEOUT_SECONDS = 25

# A monthly cost of $0.50 at S3 Standard (~$0.023 per GB) is about 21 GB.
# State is kilobytes, so 1 GiB is already a very generous ceiling.
STORAGE_CEILING_BYTES = 1024 * 1024 * 1024

# Bootstrap resource types that AWS cannot tag (bucket sub-resources).
UNTAGGABLE_BOOTSTRAP_TYPES = [
    "aws_s3_bucket_versioning",
    "aws_s3_bucket_server_side_encryption_configuration",
    "aws_s3_bucket_public_access_block",
    "aws_s3_bucket_ownership_controls",
    "aws_s3_bucket_policy",
]


# --- helpers -------------------------------------------------------------------


def new_revision() -> str:
    """Return a fresh revision value, so an apply always changes the probe."""
    return secrets.token_hex(4)


def latest_versions(s3_client: object, prefix: str = "") -> dict[str, str]:
    """Map each current object key under a prefix to its current VersionId."""
    current = {}
    paginator = s3_client.get_paginator("list_object_versions")
    for page in paginator.paginate(Bucket=STATE_BUCKET, Prefix=prefix):
        for version in page.get("Versions", []):
            if version["IsLatest"]:
                current[version["Key"]] = version["VersionId"]
    return current


def state_file_versions(s3_client: object, prefix: str) -> dict[str, str]:
    """Current VersionId of every `terraform.tfstate` key, excluding one prefix."""
    snapshot = {}
    for key, version_id in latest_versions(s3_client).items():
        if not key.endswith("terraform.tfstate"):
            continue
        if key.startswith(prefix):
            continue
        snapshot[key] = version_id
    return snapshot


def versions_of_key(s3_client: object, key: str) -> list[dict]:
    """Every version of exactly one key (not the .tflock next to it), newest first."""
    response = s3_client.list_object_versions(Bucket=STATE_BUCKET, Prefix=key)
    matching = []
    for version in response.get("Versions", []):
        if version["Key"] == key:
            matching.append(version)
    return matching


def read_state_version(s3_client: object, key: str, version_id: str) -> dict:
    """Fetch one version of a state object and parse it as JSON."""
    response = s3_client.get_object(Bucket=STATE_BUCKET, Key=key, VersionId=version_id)
    body = response["Body"].read()
    return json.loads(body)


def probe_input_in_state(state: dict) -> str:
    """Return the `input` attribute of terraform_data.probe in a parsed state."""
    for resource in state["resources"]:
        if resource["type"] == "terraform_data" and resource["name"] == "probe":
            attributes = resource["instances"][0]["attributes"]
            return attributes["input"]["value"]
    raise AssertionError("terraform_data.probe is not in the state")


def object_exists(s3_client: object, key: str) -> bool:
    """Say whether a current object exists at a key."""
    try:
        s3_client.head_object(Bucket=STATE_BUCKET, Key=key)
    except ClientError as error:
        status = error.response["ResponseMetadata"]["HTTPStatusCode"]
        if status == 404:
            return False
        raise
    return True


def hold_lock(probe: ProbeRoot, s3_admin: object) -> subprocess.Popen:
    """Start an apply that sleeps holding the lock; wait until the lock exists."""
    holder = probe.start_apply(new_revision(), LOCK_HOLD_SECONDS)
    has_lock = wait_for_object(s3_admin, probe.lock_key, LOCK_APPEAR_TIMEOUT_SECONDS)
    if not has_lock:
        holder.kill()
        stdout, stderr = holder.communicate()
        raise AssertionError(
            f"lock object never appeared\nstdout:\n{stdout}\nstderr:\n{stderr}"
        )
    return holder


def wait_for_holder(holder: subprocess.Popen) -> tuple[int, str]:
    """Wait for the lock-holding apply to finish; return its exit code and output."""
    stdout, stderr = holder.communicate(timeout=LOCK_HOLD_SECONDS + 300)
    return holder.returncode, stdout + stderr


def bootstrap_state_list(environment: dict[str, str]) -> list[str]:
    """Return the addresses in bootstrap's state (read from the bucket)."""
    result = run_terraform(["state", "list"], BOOTSTRAP_DIR, environment)
    assert result.returncode == 0, describe_result(result)
    return result.stdout.split()


def find_sso_role_arn(iam_client: object, permission_set: str) -> str:
    """Find the ARN of the Identity Center role for one permission set."""
    name_prefix = f"AWSReservedSSO_{permission_set}_"
    matches = []
    paginator = iam_client.get_paginator("list_roles")
    for page in paginator.paginate(PathPrefix=SSO_ROLE_PATH):
        for role in page["Roles"]:
            if role["RoleName"].startswith(name_prefix):
                matches.append(role["Arn"])
    assert len(matches) == 1, f"expected one {name_prefix}* role, found {matches}"
    return matches[0]


def recovery_role_arn(iam_client: object) -> str:
    """Return the ARN of OrganizationAccountAccessRole."""
    response = iam_client.get_role(RoleName=RECOVERY_ROLE_NAME)
    return response["Role"]["Arn"]


def simulate(
    iam_client: object,
    role_arn: str,
    actions: list[str],
    resource_arns: list[str],
    bucket_policy: str,
    account_id: str,
    is_secure_transport: bool,
) -> dict[tuple[str, str], str]:
    """Simulate as design 3.6 describes; map (action, resource) to the decision."""
    if is_secure_transport:
        secure_transport_value = "true"
    else:
        secure_transport_value = "false"
    context_entries = [
        {
            "ContextKeyName": "aws:PrincipalArn",
            "ContextKeyValues": [role_arn],
            "ContextKeyType": "string",
        },
        {
            "ContextKeyName": "aws:SecureTransport",
            "ContextKeyValues": [secure_transport_value],
            "ContextKeyType": "boolean",
        },
    ]
    decisions = {}
    paginator = iam_client.get_paginator("simulate_principal_policy")
    pages = paginator.paginate(
        PolicySourceArn=role_arn,
        ActionNames=actions,
        ResourceArns=resource_arns,
        ResourcePolicy=bucket_policy,
        ResourceOwner=f"arn:aws:iam::{account_id}:root",
        ContextEntries=context_entries,
    )
    for page in pages:
        for result in page["EvaluationResults"]:
            resource_specific = result.get("ResourceSpecificResults", [])
            if resource_specific:
                for specific in resource_specific:
                    pair = (result["EvalActionName"], specific["EvalResourceName"])
                    decisions[pair] = specific["EvalResourceDecision"]
            else:
                pair = (result["EvalActionName"], result["EvalResourceName"])
                decisions[pair] = result["EvalDecision"]
    return decisions


def assert_all_decisions(
    decisions: dict[tuple[str, str], str], expected: list[str]
) -> None:
    """Check there are decisions and each one is one of the expected values."""
    assert decisions, "the simulator returned no results"
    unexpected = {}
    for pair, decision in decisions.items():
        if decision not in expected:
            unexpected[pair] = decision
    assert unexpected == {}


def every_role(iam_client: object) -> list[dict]:
    """List every IAM role in the account."""
    roles = []
    paginator = iam_client.get_paginator("list_roles")
    for page in paginator.paginate():
        roles.extend(page["Roles"])
    return roles


def as_list(value: object) -> list:
    """Return a policy field that may be a single value or a list as a list."""
    if isinstance(value, list):
        return value
    return [value]


# --- AC1 -------------------------------------------------------------------------


def test_tc01_bucket_exists_in_us_east_1_owned_by_abc_bank_account(
    s3_admin: object, account_id: str
) -> None:
    """The state bucket exists, is in us-east-1 and is owned by the ABC Bank account."""
    s3_admin.head_bucket(Bucket=STATE_BUCKET, ExpectedBucketOwner=account_id)

    location = s3_admin.get_bucket_location(Bucket=STATE_BUCKET)

    # S3 reports us-east-1 as an empty (null) location constraint.
    assert location.get("LocationConstraint") is None


def test_tc03_bootstrap_rerun_plan_shows_no_changes(
    bootstrap_workdir: dict[str, str],
) -> None:
    """Re-running bootstrap once the bucket exists plans no changes (exit 0)."""
    arguments = ["plan", "-detailed-exitcode", "-input=false", "-lock=false"]

    result = run_terraform(arguments, BOOTSTRAP_DIR, bootstrap_workdir)

    assert result.returncode == 0, describe_result(result)


# --- AC2 / AC2a ---------------------------------------------------------------------


def test_tc05_probe_root_init_and_apply_store_state_in_bucket(
    probe_roots: ProbeRoots, s3_admin: object
) -> None:
    """A throwaway root with the documented backend applies with its state in S3."""
    # Arrange
    probe = probe_roots.create()

    # Act
    init_result = probe.init()
    apply_result = probe.apply(new_revision())

    # Assert
    assert init_result.returncode == 0, describe_result(init_result)
    assert apply_result.returncode == 0, describe_result(apply_result)
    assert object_exists(s3_admin, probe.key)
    assert not (probe.directory / "terraform.tfstate").exists()
    assert PROBE_RESOURCE_ADDRESS in probe.state_list()


def test_tc06_probe_apply_leaves_bootstrap_state_unchanged(
    probe_roots: ProbeRoots, s3_admin: object
) -> None:
    """Writing a probe root's state does not touch the bootstrap state object."""
    before = s3_admin.head_object(Bucket=STATE_BUCKET, Key=BOOTSTRAP_STATE_KEY)

    probe_roots.create_applied(new_revision())
    after = s3_admin.head_object(Bucket=STATE_BUCKET, Key=BOOTSTRAP_STATE_KEY)

    assert after["VersionId"] == before["VersionId"]
    assert after["ETag"] == before["ETag"]


def test_tc07_init_with_wrong_region_fails_and_creates_no_state(
    probe_roots: ProbeRoots, s3_admin: object
) -> None:
    """Init with the backend region set to us-west-2 fails and writes no state."""
    probe = probe_roots.create()

    result = probe.init(["region=us-west-2"])

    assert result.returncode != 0, describe_result(result)
    listing = s3_admin.list_objects_v2(Bucket=STATE_BUCKET, Prefix=probe.prefix)
    assert listing.get("KeyCount", 0) == 0


def test_tc08_bootstrap_state_list_works_from_a_fresh_clone(tmp_path: Path) -> None:
    """In a fresh clone, bootstrap init uses S3 and state list shows the bucket."""
    # Arrange
    branch_result = run_command(["git", "rev-parse", "--abbrev-ref", "HEAD"], REPO_ROOT)
    assert branch_result.returncode == 0, describe_result(branch_result)
    branch = branch_result.stdout.strip()
    clone_directory = tmp_path / "clone"
    clone_command = [
        "git",
        "clone",
        "--quiet",
        "--single-branch",
        "--branch",
        branch,
        f"file://{REPO_ROOT}",
        str(clone_directory),
    ]
    clone_result = run_command(clone_command, tmp_path)
    assert clone_result.returncode == 0, describe_result(clone_result)
    clone_bootstrap = clone_directory / "infra" / "bootstrap"
    environment = profile_environment(ADMIN_PROFILE)

    try:
        # Act
        init_result = run_terraform(
            ["init", "-input=false"], clone_bootstrap, environment
        )
        list_result = run_terraform(["state", "list"], clone_bootstrap, environment)

        # Assert
        assert init_result.returncode == 0, describe_result(init_result)
        assert list_result.returncode == 0, describe_result(list_result)
        assert "aws_s3_bucket.state" in list_result.stdout.split()
        assert not (clone_bootstrap / "terraform.tfstate").exists()
    finally:
        shutil.rmtree(clone_directory, ignore_errors=True)


# --- AC3 ---------------------------------------------------------------------


def test_tc12_second_apply_during_running_apply_fails_with_lock_error(
    probe_roots: ProbeRoots, s3_admin: object
) -> None:
    """A second apply during a running one fails on the lock; the first succeeds."""
    # Arrange
    probe = probe_roots.create_applied(new_revision())
    holder = hold_lock(probe, s3_admin)

    # Act
    try:
        second_result = probe.apply(new_revision())
    finally:
        holder_exit_code, holder_output = wait_for_holder(holder)

    # Assert
    assert second_result.returncode != 0, describe_result(second_result)
    assert LOCK_ERROR_TEXT in second_result.stdout + second_result.stderr
    assert holder_exit_code == 0, holder_output
    assert PROBE_RESOURCE_ADDRESS in probe.state_list()


def test_tc13_plan_and_destroy_during_running_apply_fail_with_lock_error(
    probe_roots: ProbeRoots, s3_admin: object
) -> None:
    """Plan and destroy fail while an apply holds the lock; the probe survives."""
    # Arrange
    probe = probe_roots.create_applied(new_revision())
    holder = hold_lock(probe, s3_admin)

    # Act
    try:
        plan_result = probe.terraform(["plan", "-input=false", "-lock-timeout=0s"])
        destroy_result = probe.destroy()
    finally:
        holder_exit_code, holder_output = wait_for_holder(holder)

    # Assert
    assert plan_result.returncode != 0, describe_result(plan_result)
    assert LOCK_ERROR_TEXT in plan_result.stdout + plan_result.stderr
    assert destroy_result.returncode != 0, describe_result(destroy_result)
    assert LOCK_ERROR_TEXT in destroy_result.stdout + destroy_result.stderr
    assert holder_exit_code == 0, holder_output
    assert PROBE_RESOURCE_ADDRESS in probe.state_list()


def test_tc14_lock_is_released_after_apply_and_no_stale_lock_remains(
    probe_roots: ProbeRoots, s3_admin: object
) -> None:
    """After the holding apply ends, no lock is left and a new apply succeeds."""
    # Arrange
    probe = probe_roots.create_applied(new_revision())
    holder = hold_lock(probe, s3_admin)
    holder_exit_code, holder_output = wait_for_holder(holder)
    assert holder_exit_code == 0, holder_output

    # Act
    has_stale_lock = object_exists(s3_admin, probe.lock_key)
    next_result = probe.apply(new_revision())

    # Assert
    assert not has_stale_lock
    assert next_result.returncode == 0, describe_result(next_result)
    assert not object_exists(s3_admin, probe.lock_key)


# --- AC4 ---------------------------------------------------------------------


def test_tc15_two_state_changing_applies_keep_two_readable_versions(
    probe_roots: ProbeRoots, s3_admin: object
) -> None:
    """Two state-changing applies leave 2+ versions; the older has a lower serial."""
    # Arrange
    probe = probe_roots.create()
    probe.init_or_fail()

    # Act
    probe.apply_or_fail("1")
    probe.apply_or_fail("2")

    # Assert
    versions = versions_of_key(s3_admin, probe.key)
    assert len(versions) >= 2
    current_version = None
    noncurrent_version = None
    for version in versions:
        if version["IsLatest"]:
            current_version = version
        elif noncurrent_version is None:
            noncurrent_version = version
    assert current_version is not None
    assert noncurrent_version is not None
    current_state = read_state_version(
        s3_admin, probe.key, current_version["VersionId"]
    )
    previous_state = read_state_version(
        s3_admin, probe.key, noncurrent_version["VersionId"]
    )
    assert previous_state["serial"] < current_state["serial"]


def test_tc16_restoring_an_earlier_version_brings_back_the_earlier_state(
    probe_roots: ProbeRoots, s3_admin: object
) -> None:
    """Copying the previous version over the current one restores the earlier state."""
    # Arrange
    probe = probe_roots.create()
    probe.init_or_fail()
    probe.apply_or_fail("1")
    probe.apply_or_fail("2")
    previous_version_id = None
    for version in versions_of_key(s3_admin, probe.key):
        if not version["IsLatest"]:
            previous_version_id = version["VersionId"]
            break
    assert previous_version_id is not None

    # Act: the README restore procedure (copy-object with ?versionId=).
    copy_source = {
        "Bucket": STATE_BUCKET,
        "Key": probe.key,
        "VersionId": previous_version_id,
    }
    s3_admin.copy_object(Bucket=STATE_BUCKET, Key=probe.key, CopySource=copy_source)
    plan_result = probe.terraform(
        [
            "plan",
            "-detailed-exitcode",
            "-input=false",
            "-lock-timeout=0s",
            "-var=revision=2",
        ]
    )

    # Assert
    current_version_id = latest_versions(s3_admin, probe.key)[probe.key]
    restored_state = read_state_version(s3_admin, probe.key, current_version_id)
    assert probe_input_in_state(restored_state) == "1"
    # Exit code 2 means "changes to make": the restored state holds revision 1 again.
    assert plan_result.returncode == 2, describe_result(plan_result)


def test_tc17_bucket_versioning_is_enabled(s3_admin: object) -> None:
    """get-bucket-versioning reports Status Enabled."""
    response = s3_admin.get_bucket_versioning(Bucket=STATE_BUCKET)

    assert response.get("Status") == "Enabled"


def test_tc18_no_lifecycle_rule_expires_noncurrent_versions(s3_admin: object) -> None:
    """The bucket has no lifecycle rule that expires noncurrent state versions."""
    try:
        response = s3_admin.get_bucket_lifecycle_configuration(Bucket=STATE_BUCKET)
    except ClientError as error:
        error_code = error.response["Error"]["Code"]
        assert error_code == "NoSuchLifecycleConfiguration", error_code
        return

    expiring_rules = []
    for rule in response.get("Rules", []):
        if rule.get("Status") != "Enabled":
            continue
        if "NoncurrentVersionExpiration" in rule:
            expiring_rules.append(rule.get("ID"))
    assert expiring_rules == []


# --- AC5 ---------------------------------------------------------------------


def test_tc19_all_four_public_access_blocks_are_on(s3_admin: object) -> None:
    """get-public-access-block shows all four settings true."""
    response = s3_admin.get_public_access_block(Bucket=STATE_BUCKET)

    settings = response["PublicAccessBlockConfiguration"]

    assert settings == {
        "BlockPublicAcls": True,
        "IgnorePublicAcls": True,
        "BlockPublicPolicy": True,
        "RestrictPublicBuckets": True,
    }


def test_tc20_bucket_policy_denies_all_s3_actions_without_tls(
    live_bucket_policy: str,
) -> None:
    """A Deny s3:* for everyone covers bucket and objects when TLS is not used."""
    policy = json.loads(live_bucket_policy)

    matching_statements = []
    for statement in as_list(policy["Statement"]):
        if statement.get("Effect") != "Deny":
            continue
        condition = statement.get("Condition", {})
        secure_transport = condition.get("Bool", {}).get("aws:SecureTransport")
        if as_list(secure_transport) not in [["false"], [False]]:
            continue
        principal = statement.get("Principal")
        if principal not in ["*", {"AWS": "*"}]:
            continue
        actions = as_list(statement.get("Action", []))
        if "s3:*" not in actions and "*" not in actions:
            continue
        resources = as_list(statement.get("Resource", []))
        if BUCKET_ARN in resources and BUCKET_OBJECTS_ARN in resources:
            matching_statements.append(statement)

    assert len(matching_statements) >= 1, live_bucket_policy


def test_tc21_simulator_denies_admin_state_access_without_tls(
    iam_admin: object, live_bucket_policy: str, account_id: str
) -> None:
    """Without TLS even the administrator role is explicitly denied Get and Put."""
    admin_role_arn = find_sso_role_arn(iam_admin, ADMINISTRATOR_PERMISSION_SET)

    decisions = simulate(
        iam_admin,
        admin_role_arn,
        STATE_ACTIONS,
        [BOOTSTRAP_STATE_ARN],
        live_bucket_policy,
        account_id,
        is_secure_transport=False,
    )

    assert_all_decisions(decisions, ["explicitDeny"])


def test_tc22_unsigned_requests_are_refused_and_bucket_is_not_public(
    s3_admin: object,
) -> None:
    """An unsigned read of bootstrap state is refused; the bucket is not public."""
    anonymous_config = Config(signature_version=botocore.UNSIGNED)
    anonymous_s3 = boto3.client("s3", region_name=REGION, config=anonymous_config)

    with pytest.raises(ClientError) as raised:
        anonymous_s3.get_object(Bucket=STATE_BUCKET, Key=BOOTSTRAP_STATE_KEY)
    policy_status = s3_admin.get_bucket_policy_status(Bucket=STATE_BUCKET)

    status_code = raised.value.response["ResponseMetadata"]["HTTPStatusCode"]
    assert status_code == 403
    assert policy_status["PolicyStatus"]["IsPublic"] is False


def test_tc23_plain_http_request_by_allowed_role_is_refused(
    admin_session: boto3.Session,
) -> None:
    """Admin's head-object over plain HTTP gets 403; over HTTPS it works."""
    https_s3 = admin_session.client("s3", region_name=REGION)
    http_s3 = admin_session.client(
        "s3", region_name=REGION, endpoint_url=f"http://s3.{REGION}.amazonaws.com"
    )

    https_s3.head_object(Bucket=STATE_BUCKET, Key=BOOTSTRAP_STATE_KEY)
    with pytest.raises(ClientError) as raised:
        http_s3.head_object(Bucket=STATE_BUCKET, Key=BOOTSTRAP_STATE_KEY)

    status_code = raised.value.response["ResponseMetadata"]["HTTPStatusCode"]
    assert status_code == 403


# --- AC6 ---------------------------------------------------------------------


def test_tc24_bucket_default_encryption_is_sse_s3_aes256(s3_admin: object) -> None:
    """get-bucket-encryption shows exactly one default rule, SSEAlgorithm AES256."""
    response = s3_admin.get_bucket_encryption(Bucket=STATE_BUCKET)

    rules = response["ServerSideEncryptionConfiguration"]["Rules"]

    assert len(rules) == 1
    default = rules[0]["ApplyServerSideEncryptionByDefault"]
    assert default["SSEAlgorithm"] == "AES256"


def test_tc25_state_objects_are_encrypted_with_aes256(
    probe_roots: ProbeRoots, s3_admin: object
) -> None:
    """Bootstrap state and fresh probe state are each stored with AES256."""
    probe = probe_roots.create_applied(new_revision())

    bootstrap_head = s3_admin.head_object(Bucket=STATE_BUCKET, Key=BOOTSTRAP_STATE_KEY)
    probe_head = s3_admin.head_object(Bucket=STATE_BUCKET, Key=probe.key)

    assert bootstrap_head.get("ServerSideEncryption") == "AES256"
    assert probe_head.get("ServerSideEncryption") == "AES256"


# --- AC7 ---------------------------------------------------------------------


def bucket_tags(s3_client: object) -> dict[str, str]:
    """Return the state bucket's tags as a dictionary."""
    response = s3_client.get_bucket_tagging(Bucket=STATE_BUCKET)
    tags = {}
    for tag in response["TagSet"]:
        tags[tag["Key"]] = tag["Value"]
    return tags


def test_tc26_bucket_has_exactly_the_four_cost_tags(s3_admin: object) -> None:
    """get-bucket-tagging equals the four AGENTS.md cost tags, case-sensitive."""
    tags = bucket_tags(s3_admin)

    assert tags == COST_TAGS


def test_tc27_every_taggable_bootstrap_resource_has_the_cost_tags(
    bootstrap_workdir: dict[str, str], s3_admin: object
) -> None:
    """Every taggable resource in bootstrap's state carries the four cost tags.

    The design has no separate lock store (S3-native locking), so the bucket is
    the only taggable resource. Any other taggable type fails the test until a
    tag check for it is added here.
    """
    addresses = bootstrap_state_list(bootstrap_workdir)
    checked = []
    unchecked = []

    for address in addresses:
        if address.startswith("data."):
            continue
        resource_type = address.split(".")[0]
        if resource_type in UNTAGGABLE_BOOTSTRAP_TYPES:
            continue
        if resource_type == "aws_s3_bucket":
            assert bucket_tags(s3_admin) == COST_TAGS
            checked.append(address)
        else:
            unchecked.append(address)

    print(f"tagged resources checked: {checked}; no separate lock store expected")
    assert "aws_s3_bucket.state" in checked
    assert unchecked == [], "taggable resources with no tag check"


# --- AC7a --------------------------------------------------------------------


@pytest.mark.parametrize(
    "permission_set",
    [ADMINISTRATOR_PERMISSION_SET, ENGINEERING_PERMISSION_SET],
    ids=["tc29_administrator", "tc30_engineering"],
)
def test_tc29_tc30_sso_roles_are_allowed_state_get_and_put(
    permission_set: str, iam_admin: object, live_bucket_policy: str, account_id: str
) -> None:
    """Administrator (TC29) and ABCBankEngineering (TC30) may Get and Put state."""
    role_arn = find_sso_role_arn(iam_admin, permission_set)

    decisions = simulate(
        iam_admin,
        role_arn,
        STATE_ACTIONS,
        [BOOTSTRAP_STATE_ARN, SAMPLE_ROOT_STATE_ARN],
        live_bucket_policy,
        account_id,
        is_secure_transport=True,
    )

    assert len(decisions) == 4
    assert_all_decisions(decisions, ["allowed"])


def test_tc31_recovery_role_is_allowed_state_get_and_put(
    iam_admin: object, live_bucket_policy: str, account_id: str
) -> None:
    """OrganizationAccountAccessRole keeps Get and Put on state (recovery access)."""
    role_arn = recovery_role_arn(iam_admin)

    decisions = simulate(
        iam_admin,
        role_arn,
        STATE_ACTIONS,
        [BOOTSTRAP_STATE_ARN, SAMPLE_ROOT_STATE_ARN],
        live_bucket_policy,
        account_id,
        is_secure_transport=True,
    )

    assert len(decisions) == 4
    assert_all_decisions(decisions, ["allowed"])


def test_tc32_every_other_role_including_service_linked_is_denied(
    iam_admin: object, live_bucket_policy: str, account_id: str
) -> None:
    """Every other role, service-linked roles included, is denied Get and Put."""
    # Arrange
    allowed_arns = [
        find_sso_role_arn(iam_admin, ADMINISTRATOR_PERMISSION_SET),
        find_sso_role_arn(iam_admin, ENGINEERING_PERMISSION_SET),
        recovery_role_arn(iam_admin),
    ]
    roles_to_check = []
    for role in every_role(iam_admin):
        if role["Arn"] not in allowed_arns:
            roles_to_check.append(role["Arn"])
    assert roles_to_check, "no other roles found in the account to check"

    # Act
    allowed_anyway = {}
    for role_arn in roles_to_check:
        decisions = simulate(
            iam_admin,
            role_arn,
            STATE_ACTIONS,
            [BOOTSTRAP_STATE_ARN],
            live_bucket_policy,
            account_id,
            is_secure_transport=True,
        )
        for pair, decision in decisions.items():
            if decision == "allowed":
                allowed_anyway[role_arn] = pair

    # Assert
    print(f"roles checked ({len(roles_to_check)}): {roles_to_check}")
    assert allowed_anyway == {}


@pytest.mark.parametrize(
    "probe_role_name",
    [ENGINEERING_PROBE_ROLE_NAME, OTHER_PROBE_ROLE_NAME],
    ids=["eng_path_with_boundary", "root_path_without_boundary"],
)
def test_tc33_probe_roles_granted_state_access_are_explicitly_denied(
    probe_role_name: str,
    state_probe_roles: dict[str, str],
    iam_admin: object,
    live_bucket_policy: str,
    account_id: str,
) -> None:
    """A probe role that grants itself state access is still explicitly denied."""
    role_arn = state_probe_roles[probe_role_name]

    decisions = simulate(
        iam_admin,
        role_arn,
        STATE_ACTIONS,
        [BOOTSTRAP_STATE_ARN],
        live_bucket_policy,
        account_id,
        is_secure_transport=True,
    )

    assert len(decisions) == 2
    assert_all_decisions(decisions, ["explicitDeny"])


def test_tc34_bucket_policy_has_no_open_allow_and_no_foreign_principal(
    live_bucket_policy: str, account_id: str
) -> None:
    """No Allow to "*" without a condition, and no principal from another account."""
    policy = json.loads(live_bucket_policy)
    problems = []

    for statement in as_list(policy["Statement"]):
        principal = statement.get("Principal")
        is_open_principal = principal in ["*", {"AWS": "*"}]
        if statement.get("Effect") == "Allow" and is_open_principal:
            if not statement.get("Condition"):
                problems.append(f"open Allow: {statement.get('Sid')}")
        if isinstance(principal, dict):
            for principal_values in principal.values():
                for value in as_list(principal_values):
                    is_account_arn = value.startswith("arn:")
                    if is_account_arn and f":{account_id}:" not in value:
                        problems.append(f"foreign principal {value}")

    assert problems == []


@pytest.mark.parametrize(
    "permission_set",
    [ADMINISTRATOR_PERMISSION_SET, ENGINEERING_PERMISSION_SET],
    ids=["administrator", "engineering"],
)
def test_tc35_sso_roles_are_allowed_to_list_the_bucket(
    permission_set: str, iam_admin: object, live_bucket_policy: str, account_id: str
) -> None:
    """Administrator and engineering may s3:ListBucket, which the backend needs."""
    role_arn = find_sso_role_arn(iam_admin, permission_set)

    decisions = simulate(
        iam_admin,
        role_arn,
        ["s3:ListBucket"],
        [BUCKET_ARN],
        live_bucket_policy,
        account_id,
        is_secure_transport=True,
    )

    assert len(decisions) == 1
    assert_all_decisions(decisions, ["allowed"])


# --- AC8 ---------------------------------------------------------------------


def test_tc36_destroying_probe_root_leaves_bucket_and_other_state_in_place(
    probe_roots: ProbeRoots, s3_admin: object
) -> None:
    """Probe destroy exits 0; bucket, versioning and other state stay unchanged."""
    # Arrange
    probe = probe_roots.create_applied(new_revision())
    snapshot = state_file_versions(s3_admin, probe.prefix)
    assert BOOTSTRAP_STATE_KEY in snapshot

    # Act
    destroy_result = probe.destroy()

    # Assert
    assert destroy_result.returncode == 0, describe_result(destroy_result)
    s3_admin.head_bucket(Bucket=STATE_BUCKET)
    versioning = s3_admin.get_bucket_versioning(Bucket=STATE_BUCKET)
    assert versioning.get("Status") == "Enabled"
    after = state_file_versions(s3_admin, probe.prefix)
    for key, version_id in snapshot.items():
        assert after.get(key) == version_id, key


def test_tc37_bootstrap_state_lists_same_resources_after_probe_destroy(
    probe_roots: ProbeRoots, bootstrap_workdir: dict[str, str]
) -> None:
    """Bootstrap's state list is the same before and after a probe root is destroyed."""
    probe = probe_roots.create_applied(new_revision())
    before = bootstrap_state_list(bootstrap_workdir)

    destroy_result = probe.destroy()
    after = bootstrap_state_list(bootstrap_workdir)

    assert destroy_result.returncode == 0, describe_result(destroy_result)
    assert "aws_s3_bucket.state" in before
    assert after == before


# --- AC8a --------------------------------------------------------------------


def test_tc40_total_stored_bytes_are_far_below_the_cost_ceiling(
    s3_admin: object,
) -> None:
    """All versions together are far below the ~21 GB that costs $0.50 a month."""
    total_bytes = 0
    paginator = s3_admin.get_paginator("list_object_versions")

    for page in paginator.paginate(Bucket=STATE_BUCKET):
        for version in page.get("Versions", []):
            total_bytes += version["Size"]

    print(f"total stored bytes across all versions: {total_bytes}")
    assert total_bytes < STORAGE_CEILING_BYTES


# --- Cleanup (AC2, AC8) ------------------------------------------------------


def test_tc44_probe_teardown_removes_only_its_own_state_and_lock(
    probe_roots: ProbeRoots, s3_admin: object
) -> None:
    """Probe teardown removes its own versions, markers and lock, and nothing else."""
    # Arrange
    probe = probe_roots.create_applied(new_revision())
    probe.apply_or_fail(new_revision())
    other_state_before = state_file_versions(s3_admin, probe.prefix)

    # Act
    remove_probe_root(probe, s3_admin)

    # Assert
    leftovers = s3_admin.list_object_versions(Bucket=STATE_BUCKET, Prefix=probe.prefix)
    assert leftovers.get("Versions", []) == []
    assert leftovers.get("DeleteMarkers", []) == []
    assert not object_exists(s3_admin, probe.lock_key)
    assert not probe.directory.exists()
    other_state_after = state_file_versions(s3_admin, probe.prefix)
    assert other_state_after == other_state_before
