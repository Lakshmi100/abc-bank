"""Pytest setup for the infra tests: the `aws` gate and the real-AWS fixtures.

Tests marked `aws` need the ABC Bank account. They are skipped unless
ABC_RUN_AWS_TESTS=1, so a plain `pytest` never reaches AWS. Profiles come from
ABC_BANK_ADMIN_PROFILE (default fnd-abc-bank-admin) and
ABC_BANK_ENGINEERING_PROFILE (default fnd-abc-bank-engineering).

Every fixture here removes what it creates in its teardown, even when a test
fails: throwaway state objects under tests/abc-3/<run-id>/, probe IAM roles
and temporary directories. Nothing billable is created.
"""

import os
import time

import boto3
import pytest
from aws_support import (
    ADMIN_PROFILE,
    ENGINEERING_PROBE_ROLE_NAME,
    ENGINEERING_PROBE_ROLE_PATH,
    ENGINEERING_PROFILE,
    OTHER_PROBE_ROLE_NAME,
    OTHER_PROBE_ROLE_PATH,
    ProbeRoots,
    create_probe_role,
    delete_role_if_present,
    find_permissions_boundary_arn,
    profile_environment,
)
from infra_support import (
    BOOTSTRAP_DIR,
    REGION,
    STATE_BUCKET,
    describe_result,
    run_terraform,
)

AWS_OPT_IN_VARIABLE = "ABC_RUN_AWS_TESTS"


def pytest_configure(config: pytest.Config) -> None:
    """Register the `aws` marker (pyproject.toml may register it too)."""
    config.addinivalue_line("markers", "aws: needs real AWS (ABC Bank account)")


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Skip every `aws` test unless the run opted in with ABC_RUN_AWS_TESTS=1."""
    if os.environ.get(AWS_OPT_IN_VARIABLE) == "1":
        return
    skip_aws = pytest.mark.skip(
        reason=f"real AWS test: set {AWS_OPT_IN_VARIABLE}=1 to run"
    )
    for item in items:
        if "aws" in item.keywords:
            item.add_marker(skip_aws)


# Framework note: @pytest.fixture registers the function below as a fixture.
# A test that has a parameter with the same name receives what it returns.
# scope="session" means it is built once and shared by every test in the run.
@pytest.fixture(scope="session")
def admin_session() -> boto3.Session:
    """boto3 session for the ABC Bank Administrator profile."""
    return boto3.Session(profile_name=ADMIN_PROFILE, region_name=REGION)


@pytest.fixture(scope="session")
def engineering_session() -> boto3.Session:
    """boto3 session for the ABC Bank ABCBankEngineering profile."""
    return boto3.Session(profile_name=ENGINEERING_PROFILE, region_name=REGION)


@pytest.fixture(scope="session")
def account_id(admin_session: boto3.Session, engineering_session: boto3.Session) -> str:
    """The ABC Bank account ID, after checking both profiles share one account."""
    admin_identity = admin_session.client("sts").get_caller_identity()
    engineering_identity = engineering_session.client("sts").get_caller_identity()
    assert admin_identity["Account"] == engineering_identity["Account"], (
        f"{ADMIN_PROFILE} and {ENGINEERING_PROFILE} point at different accounts"
    )
    return admin_identity["Account"]


@pytest.fixture(scope="session")
def s3_admin(admin_session: boto3.Session, account_id: str) -> object:
    """S3 client as admin (bucket reads, version listing, cleanup)."""
    return admin_session.client("s3", region_name=REGION)


@pytest.fixture(scope="session")
def iam_admin(admin_session: boto3.Session, account_id: str) -> object:
    """IAM client as admin (role listing, simulator, probe-role cleanup)."""
    return admin_session.client("iam")


@pytest.fixture(scope="session")
def iam_engineering(engineering_session: boto3.Session, account_id: str) -> object:
    """IAM client as the engineering role (creates the bounded /eng/ probe role)."""
    return engineering_session.client("iam")


@pytest.fixture(scope="session")
def live_bucket_policy(s3_admin: object) -> str:
    """The state bucket's policy JSON as it is in AWS now."""
    response = s3_admin.get_bucket_policy(Bucket=STATE_BUCKET)
    return response["Policy"]


@pytest.fixture(scope="session")
def probe_roots(s3_admin: object) -> ProbeRoots:
    """Factory for throwaway probe roots; tears every one of them down at the end."""
    roots = ProbeRoots(s3_admin)
    # Framework note: `yield` hands the value to the tests; the code after it
    # runs once they have finished, even if one of them failed.
    yield roots
    roots.remove_all()


@pytest.fixture(scope="session")
def bootstrap_workdir(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """Initialise infra/bootstrap/ against its real backend, as admin, read-only.

    Terraform's working data goes to a temp TF_DATA_DIR so nothing is written
    into the repo, and the committed lock file is used as is. Returns the
    environment to pass to later terraform commands in infra/bootstrap/.
    """
    data_directory = tmp_path_factory.mktemp("bootstrap-tf-data")
    environment = profile_environment(ADMIN_PROFILE)
    environment["TF_DATA_DIR"] = str(data_directory)
    result = run_terraform(
        ["init", "-input=false", "-lockfile=readonly"], BOOTSTRAP_DIR, environment
    )
    assert result.returncode == 0, describe_result(result)
    return environment


@pytest.fixture(scope="session")
def state_probe_roles(
    iam_admin: object, iam_engineering: object, account_id: str
) -> dict[str, str]:
    """The two design 3.6 probe roles, mapped name to ARN; deleted in teardown.

    `/eng/abc-3-state-probe` is created by the engineering role with the
    engineering permissions boundary; `/abc-3-state-probe-other` is created by
    admin with no boundary. Both grant themselves s3:GetObject/PutObject on
    the bucket, so only the bucket policy can deny them.
    """
    # Leftovers from an interrupted earlier run are test-owned; remove them first.
    delete_role_if_present(iam_admin, ENGINEERING_PROBE_ROLE_NAME)
    delete_role_if_present(iam_admin, OTHER_PROBE_ROLE_NAME)
    roles = {}
    try:
        boundary_arn = find_permissions_boundary_arn(iam_admin)
        roles[ENGINEERING_PROBE_ROLE_NAME] = create_probe_role(
            iam_engineering,
            ENGINEERING_PROBE_ROLE_NAME,
            ENGINEERING_PROBE_ROLE_PATH,
            account_id,
            boundary_arn,
        )
        roles[OTHER_PROBE_ROLE_NAME] = create_probe_role(
            iam_admin, OTHER_PROBE_ROLE_NAME, OTHER_PROBE_ROLE_PATH, account_id, None
        )
        # New IAM roles take a few seconds to become visible everywhere.
        time.sleep(10)
        yield roles
    finally:
        delete_role_if_present(iam_admin, ENGINEERING_PROBE_ROLE_NAME)
        delete_role_if_present(iam_admin, OTHER_PROBE_ROLE_NAME)
