"""Shared constants and helpers for the ABC-4 (KMS key) tests.

Nothing here runs on import. No function changes the key, its policy or its
alias: the tests only read them, use the key, and ask the policy simulator.
"""

import fnmatch
import time
from datetime import UTC, datetime

from infra_support import COST_TAGS, FOUNDATION_DIR, terraform_files

KEY_ALIAS_NAME = "abc-bank-kms-key"
KEY_ALIAS = f"alias/{KEY_ALIAS_NAME}"
LOG_GROUP_PREFIXES = ["/aws/rds/", "/abc-bank/core-banking/"]
KEY_LOOKUP_STATE_PREFIX = "tests/abc-4/"

# Everything the tests create that has a free name starts with this.
TEST_NAME_PREFIX = "abc-4-"

# A new alias can take about 5 minutes to count in kms:ResourceAliases, which
# FND-3's grants to the engineering role depend on (design section 5).
ALIAS_SETTLE_SECONDS = 330
DELETION_WAIT_SECONDS = 120


# --- Terraform ---------------------------------------------------------------


def require_foundation_root() -> None:
    """Fail clearly when infra/foundation/ has no Terraform files yet."""
    foundation_files = []
    if FOUNDATION_DIR.is_dir():
        foundation_files = terraform_files(FOUNDATION_DIR)
    assert foundation_files, f"{FOUNDATION_DIR} has no .tf files"


def resolve_variables(value: object, variables: dict[str, dict]) -> object:
    """Replace ${var.name} in a Terraform value with that variable's default."""
    if not isinstance(value, str):
        return value
    resolved = value
    for variable_name, body in variables.items():
        reference = f"${{var.{variable_name}}}"
        default = body.get("default")
        if resolved == reference:
            # The whole value is the variable, so keep its type (number, list...).
            return default
        resolved = resolved.replace(reference, str(default))
    return resolved


# --- Key policy --------------------------------------------------------------


def as_list(value: object) -> list:
    """Return a policy field that may be a single value or a list as a list."""
    if isinstance(value, list):
        return value
    return [value]


def allow_statements(policy: dict) -> list[dict]:
    """Return the Allow statements of a policy."""
    statements = []
    for statement in as_list(policy["Statement"]):
        if statement["Effect"] == "Allow":
            statements.append(statement)
    return statements


def principals_of_type(statement: dict, principal_type: str) -> list[str]:
    """Return a statement's principals of one type ("AWS", "Service"...).

    A bare "*" principal counts as an "AWS" principal.
    """
    principal = statement.get("Principal", {})
    if isinstance(principal, str):
        if principal_type == "AWS":
            return [principal]
        return []
    return as_list(principal.get(principal_type, []))


def statement_covers(statement: dict, action: str) -> bool:
    """Say whether a statement's actions include one action, counting wildcards."""
    for pattern in as_list(statement.get("Action", [])):
        if fnmatch.fnmatchcase(action.lower(), pattern.lower()):
            return True
    return False


def is_account_root(principal: str, account_id: str) -> bool:
    """Say whether a principal is the account itself (its root ARN or its ID)."""
    return principal in [account_id, f"arn:aws:iam::{account_id}:root"]


def is_unexpected_grantee(
    principal: str, account_id: str, expected_role_arns: list[str]
) -> bool:
    """Say whether a principal is a role or user that story R3 does not list.

    AWS services, AWS's own infrastructure sessions, service-linked roles and
    the account itself are not.
    """
    is_expected_role = principal in expected_role_arns
    is_service = principal.endswith(".amazonaws.com")
    is_service_linked_role = ":role/aws-service-role/" in principal
    is_aws_session = ":assumed-role/aws:" in principal
    is_account = is_account_root(principal, account_id)
    is_allowed = (
        is_expected_role
        or is_service
        or is_service_linked_role
        or is_aws_session
        or is_account
    )
    return not is_allowed


def requires_account(
    statement: dict, account_id: str, condition_keys: list[str]
) -> bool:
    """Say whether a statement applies only to the given account.

    Only these operators count: they also fail when the value is missing, which
    the ...IfExists and ForAllValues: operators do not.
    """
    for operator, entries in statement.get("Condition", {}).items():
        if operator not in ["StringEquals", "StringEqualsIgnoreCase", "StringLike"]:
            continue
        for condition_key, values in entries.items():
            is_account_key = condition_key.lower() in condition_keys
            if is_account_key and as_list(values) == [account_id]:
                return True
    return False


# --- Policy simulator --------------------------------------------------------


def context_entry(name: str, values: list[str], value_type: str) -> dict:
    """Build one context entry for the IAM policy simulator."""
    return {
        "ContextKeyName": name,
        "ContextKeyValues": values,
        "ContextKeyType": value_type,
    }


def key_context(extra_entries: list[dict] | None = None) -> list[dict]:
    """Simulator context for the key: its alias, plus any extra entries.

    Without the alias FND-3's statements don't match, and a denial means nothing.
    """
    entries = [context_entry("kms:ResourceAliases", [KEY_ALIAS], "stringList")]
    if extra_entries is not None:
        entries.extend(extra_entries)
    return entries


def results_by_action(pages: object) -> dict[str, dict]:
    """Map each simulated action to its decision and what the boundary said.

    `boundary_allows` is None when the role has no permissions boundary.
    """
    results = {}
    for page in pages:
        for result in page["EvaluationResults"]:
            decision = result["EvalDecision"]
            boundary_detail = result.get("PermissionsBoundaryDecisionDetail")
            for specific in result.get("ResourceSpecificResults", []):
                decision = specific["EvalResourceDecision"]
                boundary_detail = specific.get(
                    "PermissionsBoundaryDecisionDetail", boundary_detail
                )
            boundary_allows = None
            if boundary_detail is not None:
                boundary_allows = boundary_detail["AllowedByPermissionsBoundary"]
            results[result["EvalActionName"]] = {
                "decision": decision,
                "boundary_allows": boundary_allows,
            }
    assert results, "the simulator returned no results"
    return results


def simulate_key_access(
    iam_client: object,
    role_arn: str,
    actions: list[str],
    key_arn: str,
    extra_context: list[dict] | None = None,
) -> dict[str, dict]:
    """Simulate a role's actions on the key, without a resource policy (design 3.5)."""
    paginator = iam_client.get_paginator("simulate_principal_policy")
    pages = paginator.paginate(
        PolicySourceArn=role_arn,
        ActionNames=actions,
        ResourceArns=[key_arn],
        ContextEntries=key_context(extra_context),
    )
    return results_by_action(pages)


def simulate_key_access_with_key_policy(
    iam_client: object,
    role_arn: str,
    actions: list[str],
    key_arn: str,
    key_policy: str,
    account_id: str,
) -> dict[str, dict]:
    """Simulate with the key policy as resource policy, as AC4 words it."""
    principal_entry = context_entry("aws:PrincipalArn", [role_arn], "string")
    paginator = iam_client.get_paginator("simulate_principal_policy")
    pages = paginator.paginate(
        PolicySourceArn=role_arn,
        ActionNames=actions,
        ResourceArns=[key_arn],
        ResourcePolicy=key_policy,
        ResourceOwner=f"arn:aws:iam::{account_id}:root",
        ContextEntries=key_context([principal_entry]),
    )
    return results_by_action(pages)


def actions_not_decided(
    results: dict[str, dict], actions: list[str], expected: list[str]
) -> dict[str, str]:
    """Return the actions whose decision is missing or not one of the expected ones."""
    unexpected = {}
    for action in actions:
        decision = results.get(action, {}).get("decision", "missing")
        if decision not in expected:
            unexpected[action] = decision
    return unexpected


# --- AWS resources the tests create ------------------------------------------


def wait_for_alias_to_settle(kms_admin: object, key_id: str) -> None:
    """Sleep until the alias is old enough for FND-3's grants to see it.

    Returns at once except in the first minutes after the first apply.
    """
    paginator = kms_admin.get_paginator("list_aliases")
    for page in paginator.paginate(KeyId=key_id):
        for alias in page["Aliases"]:
            if alias["AliasName"] != KEY_ALIAS:
                continue
            age = datetime.now(UTC) - alias["LastUpdatedDate"]
            remaining_seconds = ALIAS_SETTLE_SECONDS - age.total_seconds()
            if remaining_seconds > 0:
                time.sleep(remaining_seconds)
            return
    raise AssertionError(f"{KEY_ALIAS} does not point to key {key_id}")


def find_log_group(logs_client: object, name: str) -> dict | None:
    """Return the log group with exactly this name, or None."""
    paginator = logs_client.get_paginator("describe_log_groups")
    for page in paginator.paginate(logGroupNamePrefix=name):
        for log_group in page["logGroups"]:
            if log_group["logGroupName"] == name:
                return log_group
    return None


def is_secret_present(secrets_client: object, name: str) -> bool:
    """Say whether a secret exists (one waiting for deletion still does)."""
    try:
        secrets_client.describe_secret(SecretId=name)
    except secrets_client.exceptions.ResourceNotFoundException:
        return False
    return True


def wait_for_secret_to_go(secrets_client: object, name: str) -> bool:
    """Poll until a deleted secret is gone; AWS removes it a little after the call."""
    deadline = time.monotonic() + DELETION_WAIT_SECONDS
    while time.monotonic() < deadline:
        if not is_secret_present(secrets_client, name):
            return True
        time.sleep(3)
    return False


class CreatedResources:
    """Creates test secrets and log groups, and removes them as admin.

    Each name is recorded before the create call, so a create that was expected
    to fail but didn't, or that timed out, is still cleaned up.
    """

    def __init__(self, logs_admin: object, secrets_admin: object) -> None:
        """Start with nothing created."""
        self.logs_admin = logs_admin
        self.secrets_admin = secrets_admin
        self.log_group_names: list[str] = []
        self.secret_names: list[str] = []

    def create_log_group(self, logs_client: object, name: str, key_arn: str) -> None:
        """Create a log group encrypted with the key, as the given client's role."""
        # Teardown deletes the group, so never take over one the test did not create.
        existing = find_log_group(self.logs_admin, name)
        assert existing is None, (
            f"log group {name} already exists (perhaps from an interrupted run): "
            "check it is empty and delete it"
        )
        self.log_group_names.append(name)
        logs_client.create_log_group(
            logGroupName=name, kmsKeyId=key_arn, tags=COST_TAGS
        )

    def create_secret(
        self, secrets_client: object, name: str, value: str, key_arn: str
    ) -> None:
        """Create a secret encrypted with the key, as the given client's role."""
        tags = []
        for tag_key, tag_value in COST_TAGS.items():
            tags.append({"Key": tag_key, "Value": tag_value})
        self.secret_names.append(name)
        secrets_client.create_secret(
            Name=name, SecretString=value, KmsKeyId=key_arn, Tags=tags
        )

    def remove_all(self) -> None:
        """Delete everything created; one failed deletion does not stop the rest."""
        failures = []
        for name in self.log_group_names:
            try:
                self.logs_admin.delete_log_group(logGroupName=name)
            except self.logs_admin.exceptions.ResourceNotFoundException:
                # The test deleted it, or creating it failed as expected.
                continue
            # Any error: the remaining resources must still be deleted.
            except Exception as error:
                failures.append(f"log group {name}: {error}")
        for name in self.secret_names:
            try:
                if is_secret_present(self.secrets_admin, name):
                    self.secrets_admin.delete_secret(
                        SecretId=name, ForceDeleteWithoutRecovery=True
                    )
            except Exception as error:
                failures.append(f"secret {name}: {error}")
        assert failures == [], "delete these by hand"
