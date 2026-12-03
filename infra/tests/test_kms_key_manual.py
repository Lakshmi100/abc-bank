"""Manual ABC-4 checks, recorded as skipped tests so they show in every run.

These cases are checked by the reviewer against the pull request. The skip
reason says what to check.
Test names carry the test-plan case ID (docs/stories/ABC-4/test-plan.md).
"""

import pytest

PR_COST_REASON = (
    "manual (AC8b): reviewer checks the PR description states the key's monthly "
    "cost: about $1 plus requests."
)
POLICY_CHANGE_REASON = (
    "manual (downstream constraint): copy infra/foundation/ to a temp folder, add "
    "one statement to the key policy and run `terraform plan` as admin. Never apply "
    "it. The plan must update aws_kms_key.core_banking in place, not replace it."
)
NO_GRANTS_REASON = (
    "manual (design 3.5): the PR records that `aws kms list-grants` on the key is "
    "empty at delivery. Not repeatable, because ABC-6 adds RDS grants."
)


def test_tc35_pr_states_the_keys_monthly_cost() -> None:
    """The PR states the key's monthly cost, about $1 plus requests."""
    pytest.skip(PR_COST_REASON)


def test_tc38_key_policy_can_be_extended_without_replacing_the_key() -> None:
    """Adding a key-policy statement plans an in-place update of the key."""
    pytest.skip(POLICY_CHANGE_REASON)


def test_design_3_5_key_has_no_grants_at_delivery() -> None:
    """The PR shows the key has no grants when it is delivered."""
    pytest.skip(NO_GRANTS_REASON)
