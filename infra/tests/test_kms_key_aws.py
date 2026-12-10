"""Real-AWS checks of the ABC Bank KMS key (ABC-4).

Every test here is marked `aws` and is skipped unless ABC_RUN_AWS_TESTS=1 (see
conftest.py). Run them after infra/foundation/ has been applied.

No test changes the key, its policy or its alias, or tries to: forbidden
actions are only simulated. Test secrets, log groups, roles and probe state are
removed in fixture teardown. Nothing is billed by the hour.

Test names carry the test-plan case ID (docs/stories/ABC-4/test-plan.md), or
the design section for extra checks. Simulations follow design 3.5: no resource
policy.
"""

import json
import sys
import time
from collections.abc import Iterator

import boto3
import pytest
from aws_support import (
    ADMIN_PROFILE,
    ProbeRoot,
    ProbeRoots,
    create_probe_role,
    delete_role_if_present,
    find_permissions_boundary_arn,
    new_run_id,
    profile_environment,
    remove_probe_root,
)
from botocore.exceptions import ClientError
from infra_support import (
    BOOTSTRAP_DIR,
    BOOTSTRAP_STATE_KEY,
    COST_TAGS,
    FOUNDATION_DIR,
    KEY_LOOKUP_DIR,
    REGION,
    REPO_ROOT,
    STATE_BUCKET,
    describe_result,
    run_command,
    run_terraform,
)
from kms_support import (
    DELETION_WAIT_SECONDS,
    KEY_ALIAS,
    KEY_LOOKUP_STATE_PREFIX,
    LOG_GROUP_PREFIXES,
    TEST_NAME_PREFIX,
    CreatedResources,
    actions_not_decided,
    allow_statements,
    as_list,
    context_entry,
    find_log_group,
    is_account_root,
    is_unexpected_grantee,
    key_context,
    principals_of_type,
    requires_account,
    results_by_action,
    simulate_key_access,
    statement_covers,
    wait_for_alias_to_settle,
    wait_for_secret_to_go,
)

# ABC-3's tests already have these account lookups; import them, don't copy them.
from test_state_bucket_aws import (
    ADMINISTRATOR_PERMISSION_SET,
    ENGINEERING_PERMISSION_SET,
    find_sso_role_arn,
    recovery_role_arn,
    state_file_versions,
)

# Framework note: assigning `pytestmark` applies the `aws` marker to every
# test in this module, so conftest.py skips them all unless opted in.
pytestmark = pytest.mark.aws

TEST_TEXT = b"abc-4 test string"
FOUNDATION_STATE_KEY = "foundation/terraform.tfstate"

DENIED = ["implicitDeny", "explicitDeny"]
ALLOWED = ["allowed"]
FORBIDDEN_ACTIONS = ["kms:ScheduleKeyDeletion", "kms:DisableKey", "kms:PutKeyPolicy"]
OTHER_CHANGE_ACTIONS = [
    "kms:DisableKeyRotation",
    "kms:UpdateAlias",
    "kms:DeleteAlias",
    "kms:TagResource",
    "kms:UntagResource",
    "kms:RevokeGrant",
]
# Every AWS action that kms:Put*, kms:Disable* or kms:Schedule* can match.
KEY_CONTROL_ACTIONS = FORBIDDEN_ACTIONS + ["kms:DisableKeyRotation"]

DECRYPT_PROBE_ROLE_NAME = "abc-4-decrypt-probe"
DECRYPT_PROBE_ROLE_PATH = "/eng/"
DECRYPT_PROBE_POLICY_NAME = "abc-4-decrypt-probe-access"

ALLOWED_LOG_GROUP = "/abc-bank/core-banking/test"
REFUSED_LOG_GROUP = "/other/test"
RDS_LOG_GROUP = "/aws/rds/abc-4-test"
NEAR_MISS_LOG_GROUPS = [
    "/abc-bank/core-banking-test",
    "/aws/rds-test",
    "/test/aws/rds/x",
]
CLEANUP_LOG_GROUP = "/abc-bank/core-banking/abc-4-cleanup-test"
EVERY_TEST_LOG_GROUP = [
    ALLOWED_LOG_GROUP,
    REFUSED_LOG_GROUP,
    RDS_LOG_GROUP,
    CLEANUP_LOG_GROUP,
] + NEAR_MISS_LOG_GROUPS

ACCOUNT_CONDITION_KEYS = ["aws:principalaccount", "kms:calleraccount"]
SERVICE_CONDITION_KEYS = ACCOUNT_CONDITION_KEYS + ["aws:sourceaccount"]
# The services R3 lets use the key only for a principal in this account.
CALLER_BOUND_SERVICES = ["rds.", "secretsmanager.", "dms."]


# --- fixtures ----------------------------------------------------------------


# Framework note: @pytest.fixture registers the function below as a fixture.
# A test that has a parameter with the same name receives what it returns.
# scope="module" means it is built once and shared by the tests in this file.
@pytest.fixture(scope="module")
def kms_admin(admin_session: boto3.Session, account_id: str) -> object:
    """KMS client as admin (reads of the key, its policy, rotation and grants)."""
    return admin_session.client("kms", region_name=REGION)


@pytest.fixture(scope="module")
def key(kms_admin: object) -> dict:
    """The key's metadata, found by its alias."""
    response = kms_admin.describe_key(KeyId=KEY_ALIAS)
    return response["KeyMetadata"]


@pytest.fixture(scope="module")
def settled_alias(kms_admin: object, key: dict) -> str:
    """The key's alias, once it is old enough for the engineering role to use."""
    wait_for_alias_to_settle(kms_admin, key["KeyId"])
    return KEY_ALIAS


@pytest.fixture(scope="module")
def kms_engineering(engineering_session: boto3.Session, settled_alias: str) -> object:
    """KMS client as engineering."""
    return engineering_session.client("kms", region_name=REGION)


@pytest.fixture(scope="module")
def logs_admin(admin_session: boto3.Session, account_id: str) -> object:
    """CloudWatch Logs client as admin."""
    return admin_session.client("logs", region_name=REGION)


@pytest.fixture(scope="module")
def logs_engineering(engineering_session: boto3.Session, settled_alias: str) -> object:
    """CloudWatch Logs client as engineering."""
    return engineering_session.client("logs", region_name=REGION)


@pytest.fixture(scope="module")
def secrets_admin(admin_session: boto3.Session, account_id: str) -> object:
    """Secrets Manager client as admin (cleanup)."""
    return admin_session.client("secretsmanager", region_name=REGION)


@pytest.fixture(scope="module")
def secrets_engineering(
    engineering_session: boto3.Session, settled_alias: str
) -> object:
    """Secrets Manager client as engineering."""
    return engineering_session.client("secretsmanager", region_name=REGION)


@pytest.fixture
def created_resources(
    logs_admin: object, secrets_admin: object
) -> Iterator[CreatedResources]:
    """Creates test secrets and log groups; deletes them after each test."""
    resources = CreatedResources(logs_admin, secrets_admin)
    # Framework note: `yield` hands the value to the test; the code after it
    # runs once the test has finished, even if it failed.
    yield resources
    resources.remove_all()


@pytest.fixture(scope="module")
def live_key_policy(kms_admin: object, key: dict) -> str:
    """The key policy JSON as it is in AWS now."""
    response = kms_admin.get_key_policy(KeyId=key["KeyId"], PolicyName="default")
    return response["Policy"]


@pytest.fixture(scope="module")
def admin_role_arn(iam_admin: object) -> str:
    """ARN of the Administrator role."""
    return find_sso_role_arn(iam_admin, ADMINISTRATOR_PERMISSION_SET)


@pytest.fixture(scope="module")
def engineering_role_arn(iam_admin: object) -> str:
    """ARN of the ABCBankEngineering role."""
    return find_sso_role_arn(iam_admin, ENGINEERING_PERMISSION_SET)


@pytest.fixture(scope="module")
def expected_role_arns(
    iam_admin: object, admin_role_arn: str, engineering_role_arn: str
) -> list[str]:
    """The three roles that story R3 lets use the key."""
    return [admin_role_arn, engineering_role_arn, recovery_role_arn(iam_admin)]


@pytest.fixture(scope="module")
def decrypt_probe_role(
    iam_admin: object, iam_engineering: object, account_id: str, key: dict
) -> Iterator[str]:
    """A bounded role, created by engineering, whose own policy allows kms:Decrypt."""
    # A leftover from an interrupted earlier run is test-owned; remove it first.
    delete_role_if_present(iam_admin, DECRYPT_PROBE_ROLE_NAME)
    try:
        boundary_arn = find_permissions_boundary_arn(iam_admin)
        role_arn = create_probe_role(
            iam_engineering,
            DECRYPT_PROBE_ROLE_NAME,
            DECRYPT_PROBE_ROLE_PATH,
            account_id,
            boundary_arn,
            decrypt_policy(key["Arn"]),
            DECRYPT_PROBE_POLICY_NAME,
        )
        # New IAM roles take a few seconds to become visible everywhere.
        time.sleep(10)
        yield role_arn
    finally:
        delete_role_if_present(iam_admin, DECRYPT_PROBE_ROLE_NAME)


@pytest.fixture(scope="module")
def decrypt_decisions(
    iam_admin: object, key: dict, decrypt_probe_role: str
) -> dict[str, str]:
    """kms:Decrypt decision for every role outside /aws-service-role/."""
    role_arns = []
    last_page = {}
    paginator = iam_admin.get_paginator("list_roles")
    for page in paginator.paginate():
        last_page = page
        for role in page["Roles"]:
            if not role["Path"].startswith("/aws-service-role/"):
                role_arns.append(role["Arn"])
    assert last_page["IsTruncated"] is False, "a page of roles was skipped"

    decisions = {}
    for role_arn in role_arns:
        results = simulate_key_access(iam_admin, role_arn, ["kms:Decrypt"], key["Arn"])
        decisions[role_arn] = results["kms:Decrypt"]["decision"]
    print(f"roles checked ({len(decisions)}): {decisions}")
    # The scan must include a role that could be refused, or it proves nothing.
    assert decrypt_probe_role in decisions
    return decisions


@pytest.fixture(scope="module")
def key_lookup_roots(s3_admin: object) -> Iterator[ProbeRoots]:
    """Factory for copies of the key_lookup root; tears every one down at the end."""
    roots = ProbeRoots(s3_admin, KEY_LOOKUP_DIR, KEY_LOOKUP_STATE_PREFIX)
    yield roots
    roots.remove_all()


@pytest.fixture(scope="module")
def key_lookup(key_lookup_roots: ProbeRoots, settled_alias: str) -> ProbeRoot:
    """An initialised key_lookup root, standing in for a session root."""
    probe = key_lookup_roots.create()
    probe.init_or_fail()
    return probe


# --- helpers -----------------------------------------------------------------


def decrypt_policy(key_arn: str) -> dict:
    """IAM policy that allows kms:Decrypt on the key."""
    return {
        "Version": "2012-10-17",
        "Statement": [
            {"Effect": "Allow", "Action": "kms:Decrypt", "Resource": key_arn}
        ],
    }


def save_plan(
    probe: ProbeRoot, profile_settings: dict[str, str], extra_arguments: list[str]
) -> dict:
    """Plan a probe root into probe.tfplan; return the plan as a dictionary."""
    arguments = ["plan", "-input=false", "-out=probe.tfplan"] + extra_arguments
    plan_result = run_terraform(arguments, probe.directory, profile_settings)
    assert plan_result.returncode == 0, describe_result(plan_result)
    show_arguments = ["show", "-json", "probe.tfplan"]
    show_result = run_terraform(show_arguments, probe.directory, profile_settings)
    assert show_result.returncode == 0, describe_result(show_result)
    return json.loads(show_result.stdout)


def planned_key_arn(plan: dict) -> str:
    """Return the key ARN that a key_lookup plan outputs."""
    return plan["planned_values"]["outputs"]["kms_key_arn"]["value"]


def create_grant_decision(
    iam_client: object, role_arn: str, key_arn: str, extra_context: list[dict]
) -> str:
    """Simulate kms:CreateGrant with extra context and return the decision."""
    results = simulate_key_access(
        iam_client, role_arn, ["kms:CreateGrant"], key_arn, extra_context
    )
    return results["kms:CreateGrant"]["decision"]


def assert_refused_because_of_key(
    resources: CreatedResources, logs_client: object, name: str, key_arn: str
) -> None:
    """Check creating a log group fails on the KMS key, not on logs:CreateLogGroup."""
    with pytest.raises(ClientError) as raised:
        resources.create_log_group(logs_client, name, key_arn)

    message = str(raised.value).lower()
    assert "kms key" in message
    assert "logs:createloggroup" not in message
    assert find_log_group(resources.logs_admin, name) is None


def find_leftovers(
    iam_client: object, logs_client: object, secrets_client: object, s3_client: object
) -> list[str]:
    """List everything the ABC-4 tests may have left in the account."""
    leftovers = []
    role_paginator = iam_client.get_paginator("list_roles")
    for page in role_paginator.paginate():
        for role in page["Roles"]:
            if role["RoleName"].startswith(TEST_NAME_PREFIX):
                leftovers.append(role["Arn"])
    for name in EVERY_TEST_LOG_GROUP:
        if find_log_group(logs_client, name) is not None:
            leftovers.append(f"log group {name}")
    secret_paginator = secrets_client.get_paginator("list_secrets")
    for page in secret_paginator.paginate(IncludePlannedDeletion=True):
        for secret in page["SecretList"]:
            if secret["Name"].startswith(TEST_NAME_PREFIX):
                leftovers.append(f"secret {secret['Name']}")
    # Covers state, lock objects, old versions and delete markers.
    state_paginator = s3_client.get_paginator("list_object_versions")
    for page in state_paginator.paginate(
        Bucket=STATE_BUCKET, Prefix=KEY_LOOKUP_STATE_PREFIX
    ):
        for version in page.get("Versions", []) + page.get("DeleteMarkers", []):
            leftovers.append(f"{version['Key']} {version['VersionId']}")
    return leftovers


# --- AC1 / AC2 ---------------------------------------------------------------


def test_tc01_key_is_customer_managed_enabled_and_symmetric(
    key: dict, account_id: str
) -> None:
    """The alias finds an enabled, symmetric customer key in this account."""
    assert key["KeyManager"] == "CUSTOMER"
    assert key["KeyState"] == "Enabled"
    assert key["KeySpec"] == "SYMMETRIC_DEFAULT"
    assert key["KeyUsage"] == "ENCRYPT_DECRYPT"
    assert key["Arn"].startswith(f"arn:aws:kms:us-east-1:{account_id}:key/")


def test_tc02_rotation_is_on_every_365_days(kms_admin: object, key: dict) -> None:
    """Automatic rotation is enabled with a yearly period."""
    status = kms_admin.get_key_rotation_status(KeyId=key["KeyId"])

    assert status["KeyRotationEnabled"] is True
    assert status["RotationPeriodInDays"] == 365


# --- AC3 ---------------------------------------------------------------------


def test_tc03_engineering_can_encrypt_and_decrypt(
    kms_engineering: object, key: dict
) -> None:
    """Engineering encrypts a string by alias and gets the same string back."""
    encrypted = kms_engineering.encrypt(KeyId=KEY_ALIAS, Plaintext=TEST_TEXT)
    decrypted = kms_engineering.decrypt(CiphertextBlob=encrypted["CiphertextBlob"])

    assert decrypted["Plaintext"] == TEST_TEXT
    assert encrypted["KeyId"] == key["Arn"]
    assert decrypted["KeyId"] == key["Arn"]


def test_tc04_engineering_can_describe_generate_data_key_and_re_encrypt(
    kms_engineering: object, key: dict
) -> None:
    """Engineering has the other uses of the key that R3 lists."""
    described = kms_engineering.describe_key(KeyId=KEY_ALIAS)
    data_key = kms_engineering.generate_data_key(KeyId=KEY_ALIAS, KeySpec="AES_256")
    re_encrypted = kms_engineering.re_encrypt(
        CiphertextBlob=data_key["CiphertextBlob"],
        SourceKeyId=KEY_ALIAS,
        DestinationKeyId=KEY_ALIAS,
    )

    assert described["KeyMetadata"]["Arn"] == key["Arn"]
    assert data_key["KeyId"] == key["Arn"]
    assert re_encrypted["SourceKeyId"] == key["Arn"]
    assert re_encrypted["KeyId"] == key["Arn"]


# --- AC4 ---------------------------------------------------------------------


def test_tc05_engineering_is_denied_deleting_disabling_and_policy_changes(
    iam_admin: object, engineering_role_arn: str, key: dict
) -> None:
    """The simulator denies engineering the three actions AC4 names."""
    results = simulate_key_access(
        iam_admin, engineering_role_arn, FORBIDDEN_ACTIONS, key["Arn"]
    )

    assert actions_not_decided(results, FORBIDDEN_ACTIONS, DENIED) == {}


def test_tc05_engineering_is_refused_reading_the_key_policy_rotation_and_tags(
    kms_engineering: object, key: dict
) -> None:
    """Live, the key policy's account statement gives engineering no extra access.

    The simulator is not used with the key policy: it treats that statement as
    granting access to every role, so it reports these refused calls as allowed.
    """
    # Control: the same session and key work, so the refusals below are real.
    described = kms_engineering.describe_key(KeyId=key["Arn"])
    assert described["KeyMetadata"]["Arn"] == key["Arn"]

    with pytest.raises(ClientError) as policy_error:
        kms_engineering.get_key_policy(KeyId=key["Arn"], PolicyName="default")
    with pytest.raises(ClientError) as rotation_error:
        kms_engineering.get_key_rotation_status(KeyId=key["Arn"])
    with pytest.raises(ClientError) as tags_error:
        kms_engineering.list_resource_tags(KeyId=key["Arn"])

    for raised in [policy_error, rotation_error, tags_error]:
        assert raised.value.response["Error"]["Code"] == "AccessDeniedException"


def test_tc06_engineering_is_denied_every_other_change_to_the_key(
    iam_admin: object, engineering_role_arn: str, key: dict
) -> None:
    """The simulator denies engineering the other calls that change the key."""
    results = simulate_key_access(
        iam_admin, engineering_role_arn, OTHER_CHANGE_ACTIONS, key["Arn"]
    )

    assert actions_not_decided(results, OTHER_CHANGE_ACTIONS, DENIED) == {}


def test_tc07_control_engineering_is_allowed_encrypt_and_decrypt(
    iam_admin: object, engineering_role_arn: str, key: dict
) -> None:
    """With TC05's inputs, use of the key is allowed, so TC05's denials are real."""
    actions = ["kms:Encrypt", "kms:Decrypt"]

    results = simulate_key_access(iam_admin, engineering_role_arn, actions, key["Arn"])

    assert actions_not_decided(results, actions, ALLOWED) == {}


# --- AC4a --------------------------------------------------------------------


def test_tc08_engineering_can_create_read_and_delete_an_encrypted_secret(
    created_resources: CreatedResources, secrets_engineering: object, key: dict
) -> None:
    """Secrets Manager uses the key for engineering; the secret is then deleted."""
    # The fixed ending stops Secrets Manager reading the run ID as its own suffix.
    name = f"{TEST_NAME_PREFIX}{new_run_id()}-test"

    # Act
    created_resources.create_secret(secrets_engineering, name, "test", key["Arn"])
    value = secrets_engineering.get_secret_value(SecretId=name)
    description = secrets_engineering.describe_secret(SecretId=name)
    secrets_engineering.delete_secret(SecretId=name, ForceDeleteWithoutRecovery=True)

    # Assert
    assert value["SecretString"] == "test"
    assert description["KmsKeyId"] == key["Arn"]
    assert wait_for_secret_to_go(secrets_engineering, name)


# --- AC4b --------------------------------------------------------------------


def test_tc09_admin_can_read_the_key_policy(live_key_policy: str) -> None:
    """get-key-policy works as admin and returns a JSON policy."""
    policy = json.loads(live_key_policy)

    assert policy["Statement"]


def test_tc10_admin_is_allowed_policy_changes_deletion_and_disabling(
    iam_admin: object, admin_role_arn: str, key: dict
) -> None:
    """The simulator allows the administrator what it denies engineering."""
    results = simulate_key_access(
        iam_admin, admin_role_arn, FORBIDDEN_ACTIONS, key["Arn"]
    )

    assert actions_not_decided(results, FORBIDDEN_ACTIONS, ALLOWED) == {}


# --- AC4c --------------------------------------------------------------------


def test_tc11_exactly_the_three_expected_roles_are_allowed_to_decrypt(
    decrypt_decisions: dict[str, str], expected_role_arns: list[str]
) -> None:
    """Of every non-service-linked role, only R3's three exceptions may decrypt."""
    allowed_role_arns = []
    for role_arn, decision in decrypt_decisions.items():
        if decision == "allowed":
            allowed_role_arns.append(role_arn)

    assert sorted(allowed_role_arns) == sorted(expected_role_arns)


def test_tc12_key_policy_lets_no_unexpected_role_or_user_decrypt(
    live_key_policy: str, account_id: str, expected_role_arns: list[str]
) -> None:
    """No Allow gives kms:Decrypt to a role or user outside R3's exceptions."""
    problems = []

    for statement in allow_statements(json.loads(live_key_policy)):
        if "NotPrincipal" in statement or "NotAction" in statement:
            problems.append(f"NotPrincipal or NotAction: {statement}")
        if not statement_covers(statement, "kms:Decrypt"):
            continue
        for principal in principals_of_type(statement, "AWS"):
            if is_unexpected_grantee(principal, account_id, expected_role_arns):
                problems.append(f"{principal} may decrypt")

    assert problems == []


def test_tc12_key_policy_gives_engineering_no_control_of_the_key(
    live_key_policy: str, engineering_role_arn: str
) -> None:
    """No Allow that names engineering covers deleting, disabling or policy changes."""
    problems = []

    for statement in allow_statements(json.loads(live_key_policy)):
        if engineering_role_arn not in principals_of_type(statement, "AWS"):
            continue
        for action in KEY_CONTROL_ACTIONS:
            if statement_covers(statement, action):
                problems.append(action)

    assert problems == []


def test_tc12_no_grant_goes_to_an_unexpected_role_or_user(
    kms_admin: object, key: dict, account_id: str, expected_role_arns: list[str]
) -> None:
    """No grant on the key has a grantee outside R3's exceptions."""
    problems = []

    paginator = kms_admin.get_paginator("list_grants")
    for page in paginator.paginate(KeyId=key["KeyId"]):
        for grant in page["Grants"]:
            grantee = grant.get("GranteePrincipal", "")
            if grantee == "":
                # Grants to an AWS service name it in GranteeServicePrincipal.
                grantee = grant["GranteeServicePrincipal"]
            if is_unexpected_grantee(grantee, account_id, expected_role_arns):
                problems.append(f"{grant['GrantId']}: {grantee}")

    assert problems == []


def test_tc13_recovery_role_is_allowed_policy_changes_and_decrypt(
    iam_admin: object, key: dict
) -> None:
    """The break-glass role can repair the policy and decrypt."""
    actions = ["kms:PutKeyPolicy", "kms:Decrypt"]
    role_arn = recovery_role_arn(iam_admin)

    results = simulate_key_access(iam_admin, role_arn, actions, key["Arn"])

    assert actions_not_decided(results, actions, ALLOWED) == {}


def test_design_3_5_key_policy_is_exactly_the_two_design_statements(
    live_key_policy: str, account_id: str
) -> None:
    """The live policy holds design 3.2's two statements and nothing else."""
    # Arrange
    statements = {}
    for statement in as_list(json.loads(live_key_policy)["Statement"]):
        statements[statement["Sid"]] = statement
    log_group_arns = []
    for prefix in LOG_GROUP_PREFIXES:
        log_group_arns.append(
            f"arn:aws:logs:us-east-1:{account_id}:log-group:{prefix}*"
        )

    # Assert
    assert sorted(statements) == ["AccountIamPolicies", "CloudWatchLogs"]
    account = statements["AccountIamPolicies"]
    assert account["Effect"] == "Allow"
    assert account["Principal"] == {"AWS": f"arn:aws:iam::{account_id}:root"}
    assert as_list(account["Action"]) == ["kms:*"]
    assert as_list(account["Resource"]) == ["*"]
    assert "Condition" not in account
    logs = statements["CloudWatchLogs"]
    assert logs["Effect"] == "Allow"
    assert logs["Principal"] == {"Service": "logs.us-east-1.amazonaws.com"}
    assert sorted(as_list(logs["Action"])) == [
        "kms:Decrypt",
        "kms:Describe*",
        "kms:Encrypt",
        "kms:GenerateDataKey*",
        "kms:ReEncrypt*",
    ]
    assert as_list(logs["Resource"]) == ["*"]
    assert list(logs["Condition"]) == ["ArnLike"]
    context_condition = logs["Condition"]["ArnLike"]
    assert list(context_condition) == ["kms:EncryptionContext:aws:logs:arn"]
    allowed_arns = context_condition["kms:EncryptionContext:aws:logs:arn"]
    assert sorted(as_list(allowed_arns)) == sorted(log_group_arns)


# --- AC4d --------------------------------------------------------------------


def test_tc14_engineering_may_create_grants_for_aws_resources(
    iam_admin: object, engineering_role_arn: str, key: dict
) -> None:
    """CreateGrant is allowed when kms:GrantIsForAWSResource is true."""
    context = [context_entry("kms:GrantIsForAWSResource", ["true"], "boolean")]

    decision = create_grant_decision(
        iam_admin, engineering_role_arn, key["Arn"], context
    )

    assert decision == "allowed"


def test_tc15_engineering_may_not_create_other_grants(
    iam_admin: object, engineering_role_arn: str, key: dict
) -> None:
    """CreateGrant is denied when kms:GrantIsForAWSResource is false."""
    context = [context_entry("kms:GrantIsForAWSResource", ["false"], "boolean")]

    decision = create_grant_decision(
        iam_admin, engineering_role_arn, key["Arn"], context
    )

    assert decision in DENIED


def test_tc16_missing_grant_context_does_not_count_as_true(
    iam_admin: object, engineering_role_arn: str, key: dict
) -> None:
    """CreateGrant is denied when kms:GrantIsForAWSResource is left out."""
    decision = create_grant_decision(iam_admin, engineering_role_arn, key["Arn"], [])

    assert decision in DENIED


# --- AC5 ---------------------------------------------------------------------


def test_tc17_open_principals_are_limited_to_the_account(
    live_key_policy: str, account_id: str
) -> None:
    """Every Allow to "*" requires the ABC Bank account ID."""
    problems = []

    for statement in allow_statements(json.loads(live_key_policy)):
        if "*" not in principals_of_type(statement, "AWS"):
            continue
        if not requires_account(statement, account_id, ACCOUNT_CONDITION_KEYS):
            problems.append(statement)

    assert problems == []


def test_tc18_no_foreign_principal_and_services_act_only_for_the_account(
    live_key_policy: str, account_id: str
) -> None:
    """No principal is from another account; RDS, Secrets Manager and DMS are bound."""
    problems = []

    for statement in allow_statements(json.loads(live_key_policy)):
        for principal in principals_of_type(statement, "AWS"):
            if principal != "*" and account_id not in principal:
                problems.append(f"foreign principal {principal}")
        for service in principals_of_type(statement, "Service"):
            is_caller_bound = service.startswith(tuple(CALLER_BOUND_SERVICES))
            if is_caller_bound and not requires_account(
                statement, account_id, SERVICE_CONDITION_KEYS
            ):
                problems.append(f"{service} is not limited to the account")

    assert problems == []


def test_tc19_key_policy_keeps_the_standard_account_statement(
    live_key_policy: str, account_id: str
) -> None:
    """The account root is allowed kms:*, so the key can't become unmanageable."""
    matching_statements = []

    for statement in allow_statements(json.loads(live_key_policy)):
        for principal in principals_of_type(statement, "AWS"):
            is_full_access = "kms:*" in as_list(statement.get("Action", []))
            if is_full_access and is_account_root(principal, account_id):
                matching_statements.append(statement)

    assert len(matching_statements) == 1
    assert "Condition" not in matching_statements[0]


# --- AC4e --------------------------------------------------------------------


def test_tc20_engineering_can_create_a_core_banking_log_group_with_the_key(
    created_resources: CreatedResources, logs_engineering: object, key: dict
) -> None:
    """A log group under /abc-bank/core-banking/ can use the key."""
    created_resources.create_log_group(logs_engineering, ALLOWED_LOG_GROUP, key["Arn"])
    log_group = find_log_group(logs_engineering, ALLOWED_LOG_GROUP)
    logs_engineering.delete_log_group(logGroupName=ALLOWED_LOG_GROUP)

    assert log_group is not None
    assert log_group["kmsKeyId"] == key["Arn"]
    assert find_log_group(logs_engineering, ALLOWED_LOG_GROUP) is None


def test_tc21_engineering_cannot_create_another_log_group_with_the_key(
    created_resources: CreatedResources, logs_engineering: object, key: dict
) -> None:
    """A log group outside the two prefixes cannot use the key."""
    with pytest.raises(ClientError):
        created_resources.create_log_group(
            logs_engineering, REFUSED_LOG_GROUP, key["Arn"]
        )

    assert find_log_group(logs_engineering, REFUSED_LOG_GROUP) is None


def test_tc22_the_key_policy_refuses_the_log_group_even_for_admin(
    created_resources: CreatedResources, logs_admin: object, key: dict
) -> None:
    """Admin may create any log group, so the refusal comes from the key policy."""
    assert_refused_because_of_key(
        created_resources, logs_admin, REFUSED_LOG_GROUP, key["Arn"]
    )


# Framework note: @pytest.mark.parametrize runs the test once per value in the
# list, passing it in as the named parameter; ids name each run in the output.
@pytest.mark.parametrize("profile", ["admin", "engineering"])
def test_tc23_rds_log_group_can_use_the_key(
    profile: str,
    created_resources: CreatedResources,
    logs_admin: object,
    logs_engineering: object,
    key: dict,
) -> None:
    """A log group under /aws/rds/ can use the key (engineering: design 3.5)."""
    if profile == "admin":
        logs_client = logs_admin
    else:
        logs_client = logs_engineering

    created_resources.create_log_group(logs_client, RDS_LOG_GROUP, key["Arn"])
    log_group = find_log_group(logs_client, RDS_LOG_GROUP)
    logs_client.delete_log_group(logGroupName=RDS_LOG_GROUP)

    assert log_group is not None
    assert log_group["kmsKeyId"] == key["Arn"]
    assert find_log_group(logs_client, RDS_LOG_GROUP) is None


@pytest.mark.parametrize("name", NEAR_MISS_LOG_GROUPS)
def test_tc24_near_miss_log_group_names_cannot_use_the_key(
    name: str, created_resources: CreatedResources, logs_admin: object, key: dict
) -> None:
    """Names that only resemble the two prefixes are refused by the key policy."""
    assert_refused_because_of_key(created_resources, logs_admin, name, key["Arn"])


# --- AC4f --------------------------------------------------------------------


def test_tc25_boundary_denies_decrypt_to_a_role_engineering_created(
    iam_admin: object, decrypt_probe_role: str, key: dict
) -> None:
    """The role's own policy allows kms:Decrypt, but its boundary denies it."""
    results = simulate_key_access(
        iam_admin, decrypt_probe_role, ["kms:Decrypt"], key["Arn"]
    )

    assert results["kms:Decrypt"]["decision"] == "explicitDeny"
    assert results["kms:Decrypt"]["boundary_allows"] is False


def test_tc25_control_same_role_may_decrypt_through_secrets_manager(
    iam_admin: object, decrypt_probe_role: str, key: dict
) -> None:
    """Through an AWS service the boundary allows it, so the role's policy works."""
    via_service = context_entry(
        "kms:ViaService", ["secretsmanager.us-east-1.amazonaws.com"], "string"
    )

    results = simulate_key_access(
        iam_admin, decrypt_probe_role, ["kms:Decrypt"], key["Arn"], [via_service]
    )

    assert results["kms:Decrypt"]["decision"] == "allowed"


def test_tc26_control_same_policy_without_boundary_allows_decrypt(
    iam_admin: object, key: dict
) -> None:
    """Without the boundary the same policy allows kms:Decrypt."""
    policy_json = json.dumps(decrypt_policy(key["Arn"]))
    paginator = iam_admin.get_paginator("simulate_custom_policy")

    pages = paginator.paginate(
        PolicyInputList=[policy_json],
        ActionNames=["kms:Decrypt"],
        ResourceArns=[key["Arn"]],
        ContextEntries=key_context(),
    )
    results = results_by_action(pages)

    assert results["kms:Decrypt"]["decision"] == "allowed"


# --- AC6 ---------------------------------------------------------------------


def test_tc27_key_has_the_four_cost_tags(kms_admin: object, key: dict) -> None:
    """The key carries the four AGENTS.md cost tags, case-sensitive."""
    response = kms_admin.list_resource_tags(KeyId=key["KeyId"])

    tags = {}
    for tag in response["Tags"]:
        tags[tag["TagKey"]] = tag["TagValue"]
    for tag_key, tag_value in COST_TAGS.items():
        assert tags.get(tag_key) == tag_value, tag_key


# --- AC7 / AC8 ---------------------------------------------------------------


def test_tc28_root_looking_up_the_alias_plans_and_applies_as_engineering(
    key_lookup: ProbeRoot, key: dict
) -> None:
    """Engineering can plan and apply a root that finds the key by its alias."""
    save_plan(key_lookup, key_lookup.environment, [])
    apply_result = key_lookup.terraform(["apply", "-input=false", "probe.tfplan"])
    output_result = key_lookup.terraform(["output", "-raw", "kms_key_arn"])

    assert apply_result.returncode == 0, describe_result(apply_result)
    assert output_result.stdout == key["Arn"]


def test_tc29_root_looking_up_the_alias_plans_as_admin(
    key_lookup: ProbeRoot, key: dict
) -> None:
    """The same root plans as admin and finds the same key."""
    plan = save_plan(key_lookup, profile_environment(ADMIN_PROFILE), [])

    assert planned_key_arn(plan) == key["Arn"]


def test_tc30_plan_with_an_unknown_alias_fails_naming_the_alias(
    key_lookup: ProbeRoot,
) -> None:
    """A wrong alias fails the plan and is named in the error."""
    arguments = ["plan", "-input=false", "-var=kms_key_alias=abc-4-no-such-alias"]

    # As admin, so a missing permission can't be the reason it fails.
    result = run_terraform(
        arguments, key_lookup.directory, profile_environment(ADMIN_PROFILE)
    )

    assert result.returncode != 0, describe_result(result)
    assert "alias/abc-4-no-such-alias" in result.stderr


def test_tc32_destroying_a_session_root_leaves_the_key_enabled(
    key_lookup: ProbeRoot, kms_admin: object, key: dict
) -> None:
    """Destroying a root that uses the key leaves the key and its alias alone."""
    # Arrange
    save_plan(key_lookup, key_lookup.environment, [])
    apply_result = key_lookup.terraform(["apply", "-input=false", "probe.tfplan"])
    assert apply_result.returncode == 0, describe_result(apply_result)
    destroy_plan = save_plan(key_lookup, key_lookup.environment, ["-destroy"])
    planned_changes = []
    for change in destroy_plan["resource_changes"]:
        planned_changes.append((change["address"], change["change"]["actions"]))
    # Stop here unless the plan deletes only the probe's own resource.
    assert planned_changes == [("terraform_data.key_arn", ["delete"])]

    # Act
    destroy_result = key_lookup.terraform(["apply", "-input=false", "probe.tfplan"])

    # Assert
    assert destroy_result.returncode == 0, describe_result(destroy_result)
    response = kms_admin.describe_key(KeyId=KEY_ALIAS)
    key_after = response["KeyMetadata"]
    assert key_after["Arn"] == key["Arn"]
    assert key_after["KeyState"] == "Enabled"
    assert "DeletionDate" not in key_after


# --- Long-lived root and ABC-3 regression ------------------------------------


def test_tc37_foundation_plan_shows_no_changes(
    account_id: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """After apply, a plan of the key's root shows no changes."""
    # Keep Terraform's working data out of the repo.
    environment = profile_environment(ADMIN_PROFILE)
    environment["TF_DATA_DIR"] = str(tmp_path_factory.mktemp("foundation-tf-data"))
    init_result = run_terraform(
        ["init", "-input=false", "-lockfile=readonly"], FOUNDATION_DIR, environment
    )
    assert init_result.returncode == 0, describe_result(init_result)

    arguments = ["plan", "-detailed-exitcode", "-input=false", "-lock=false"]
    result = run_terraform(arguments, FOUNDATION_DIR, environment)

    assert result.returncode == 0, describe_result(result)


def test_tc41_terraform_state_is_still_encrypted_with_aes256(s3_admin: object) -> None:
    """The bucket default and both roots' state were not switched to the new key."""
    response = s3_admin.get_bucket_encryption(Bucket=STATE_BUCKET)
    rules = response["ServerSideEncryptionConfiguration"]["Rules"]

    default = rules[0]["ApplyServerSideEncryptionByDefault"]
    assert default["SSEAlgorithm"] == "AES256"
    for state_key in [BOOTSTRAP_STATE_KEY, FOUNDATION_STATE_KEY]:
        head = s3_admin.head_object(Bucket=STATE_BUCKET, Key=state_key)
        assert head["ServerSideEncryption"] == "AES256", state_key


def test_tc42_bootstrap_plan_shows_no_changes(
    bootstrap_workdir: dict[str, str],
) -> None:
    """ABC-4 left the state bucket and its policy unchanged."""
    arguments = ["plan", "-detailed-exitcode", "-input=false", "-lock=false"]

    result = run_terraform(arguments, BOOTSTRAP_DIR, bootstrap_workdir)

    assert result.returncode == 0, describe_result(result)


def test_tc43_abc_3_aws_tests_pass_beside_abc_4_test_resources(
    decrypt_probe_role: str, key_lookup: ProbeRoot
) -> None:
    """ABC-3's AWS tests pass while ABC-4's test role and probe state exist."""
    save_plan(key_lookup, key_lookup.environment, [])
    apply_result = key_lookup.terraform(["apply", "-input=false", "probe.tfplan"])
    assert apply_result.returncode == 0, describe_result(apply_result)

    # The opt-in variable is already set, or this test would have been skipped.
    result = run_command(
        [sys.executable, "-m", "pytest", "infra/tests/test_state_bucket_aws.py"],
        REPO_ROOT,
        timeout_seconds=1800,
    )

    assert result.returncode == 0, describe_result(result)


# --- Cleanup. Keep this test last: it removes the fixtures' own resources. -----


def test_tc44_teardown_leaves_nothing_behind(
    created_resources: CreatedResources,
    decrypt_probe_role: str,
    key_lookup_roots: ProbeRoots,
    iam_admin: object,
    logs_admin: object,
    secrets_admin: object,
    s3_admin: object,
    key: dict,
) -> None:
    """The fixtures' cleanup removes all test resources and no other state."""
    # Arrange: one of everything the tests create.
    other_state_before = state_file_versions(s3_admin, KEY_LOOKUP_STATE_PREFIX)
    created_resources.create_log_group(logs_admin, CLEANUP_LOG_GROUP, key["Arn"])
    secret_name = f"{TEST_NAME_PREFIX}{new_run_id()}-test"
    created_resources.create_secret(secrets_admin, secret_name, "test", key["Arn"])
    probe = key_lookup_roots.create()
    probe.init_or_fail()
    save_plan(probe, probe.environment, [])
    apply_result = probe.terraform(["apply", "-input=false", "probe.tfplan"])
    assert apply_result.returncode == 0, describe_result(apply_result)

    # Act: the same calls the fixtures make in teardown.
    created_resources.remove_all()
    delete_role_if_present(iam_admin, DECRYPT_PROBE_ROLE_NAME)
    for created_probe in key_lookup_roots.created:
        remove_probe_root(created_probe, s3_admin)

    # Assert: deletions take a little while to show in list calls.
    deadline = time.monotonic() + DELETION_WAIT_SECONDS
    leftovers = find_leftovers(iam_admin, logs_admin, secrets_admin, s3_admin)
    while leftovers != [] and time.monotonic() < deadline:
        time.sleep(5)
        leftovers = find_leftovers(iam_admin, logs_admin, secrets_admin, s3_admin)
    assert leftovers == []
    other_state_after = state_file_versions(s3_admin, KEY_LOOKUP_STATE_PREFIX)
    assert other_state_after == other_state_before
