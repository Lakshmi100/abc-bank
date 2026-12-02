"""Manual ABC-3 checks, recorded as skipped tests so they show in every run.

These cases cannot be automated: they are checked by the reviewer against
the pull request. The skip reason says what to check.
Test names carry the test-plan case ID (docs/stories/ABC-3/test-plan.md).
"""

import pytest

FIRST_RUN_REASON = (
    "manual (AC1): the empty-account first run of infra/README.md happens once. "
    "Reviewer checks the PR contains the first-run log: every command exits 0, "
    "head-bucket succeeds, the bucket is in us-east-1 and owned by the ABC Bank "
    "account. The repeatable check is TC03 (re-run plan shows no changes)."
)
PR_COST_REASON = (
    "manual (AC8a): reviewer checks the PR description states the bucket's "
    "expected monthly cost and that it is under $0.50. Backed by TC40."
)


def test_tc01_first_run_log_from_empty_account_is_in_the_pr() -> None:
    """The PR holds the log of the README's first run in an empty account."""
    pytest.skip(FIRST_RUN_REASON)


def test_tc39_pr_states_monthly_cost_under_fifty_cents() -> None:
    """The PR states the bucket's expected monthly cost, under $0.50."""
    pytest.skip(PR_COST_REASON)
