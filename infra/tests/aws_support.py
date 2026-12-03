"""Helpers for the real-AWS infra tests: profiles, probe roots and probe roles.

Used by conftest.py fixtures and by test_state_bucket_aws.py. Nothing here
runs on import; every function that reaches AWS is called only from tests
marked `aws`.
"""

import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from infra_support import (
    COST_TAGS,
    PROBE_KEY_PREFIX,
    REGION,
    STATE_BUCKET,
    STATE_PROBE_DIR,
    describe_result,
    run_terraform,
)

ADMIN_PROFILE = os.environ.get("ABC_BANK_ADMIN_PROFILE", "fnd-abc-bank-admin")
ENGINEERING_PROFILE = os.environ.get(
    "ABC_BANK_ENGINEERING_PROFILE", "fnd-abc-bank-engineering"
)

ENGINEERING_PROBE_ROLE_NAME = "abc-3-state-probe"
ENGINEERING_PROBE_ROLE_PATH = "/eng/"
OTHER_PROBE_ROLE_NAME = "abc-3-state-probe-other"
OTHER_PROBE_ROLE_PATH = "/"
PROBE_ROLE_POLICY_NAME = "abc-3-state-probe-access"
ENGINEERING_BOUNDARY_NAME = "EngineeringPermissionsBoundary"


def new_run_id() -> str:
    """Return a unique run id: a UTC timestamp plus a random suffix (design 3.2)."""
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    suffix = secrets.token_hex(3)
    return f"{timestamp}-{suffix}"


def profile_environment(profile: str) -> dict[str, str]:
    """Environment for a terraform or aws command run as one CLI profile."""
    return {"AWS_PROFILE": profile, "AWS_REGION": REGION, "AWS_DEFAULT_REGION": REGION}


def delete_every_version(s3_client: object, prefix: str) -> None:
    """Delete every object version and delete marker under a key prefix."""
    paginator = s3_client.get_paginator("list_object_versions")
    pages = paginator.paginate(Bucket=STATE_BUCKET, Prefix=prefix)
    for page in pages:
        to_delete = []
        for version in page.get("Versions", []):
            to_delete.append({"Key": version["Key"], "VersionId": version["VersionId"]})
        for marker in page.get("DeleteMarkers", []):
            to_delete.append({"Key": marker["Key"], "VersionId": marker["VersionId"]})
        if to_delete:
            s3_client.delete_objects(Bucket=STATE_BUCKET, Delete={"Objects": to_delete})


class ProbeRoot:
    """A copy of the state_probe fixture in a temp directory, with its own state key.

    Terraform runs as the engineering profile (design 3.6), so these runs also
    prove the engineering role's real access to state. Another story's tests can
    pass their own fixture directory and state key prefix.
    """

    def __init__(
        self,
        parent_directory: Path,
        fixture_directory: Path = STATE_PROBE_DIR,
        key_prefix: str = PROBE_KEY_PREFIX,
    ) -> None:
        """Copy the fixture into a new temp directory and choose a unique key."""
        self.run_id = new_run_id()
        self.prefix = f"{key_prefix}{self.run_id}/"
        self.key = f"{self.prefix}terraform.tfstate"
        self.lock_key = f"{self.key}.tflock"
        self.directory = parent_directory / self.run_id
        shutil.copytree(fixture_directory, self.directory)
        self.environment = profile_environment(ENGINEERING_PROFILE)
        self.is_initialised = False

    def terraform(self, arguments: list[str]) -> subprocess.CompletedProcess:
        """Run terraform in this probe root as the engineering profile."""
        return run_terraform(arguments, self.directory, self.environment)

    def init(
        self, extra_backend_config: list[str] | None = None
    ) -> subprocess.CompletedProcess:
        """Run terraform init with this probe's key and any extra backend settings."""
        arguments = ["init", "-input=false", f"-backend-config=key={self.key}"]
        if extra_backend_config is not None:
            for setting in extra_backend_config:
                arguments.append(f"-backend-config={setting}")
        result = self.terraform(arguments)
        if result.returncode == 0:
            self.is_initialised = True
        return result

    def init_or_fail(self) -> None:
        """Run init and fail the test at once if it does not succeed."""
        result = self.init()
        assert result.returncode == 0, describe_result(result)

    def apply_arguments(self, revision: str, hold_seconds: int) -> list[str]:
        """Arguments for a non-interactive apply with the given inputs."""
        return [
            "apply",
            "-auto-approve",
            "-input=false",
            "-lock-timeout=0s",
            f"-var=revision={revision}",
            f"-var=hold_seconds={hold_seconds}",
        ]

    def apply(
        self, revision: str, hold_seconds: int = 0
    ) -> subprocess.CompletedProcess:
        """Run terraform apply with the given inputs and wait for it."""
        arguments = self.apply_arguments(revision, hold_seconds)
        return self.terraform(arguments)

    def apply_or_fail(self, revision: str) -> None:
        """Apply and fail the test at once if it does not succeed (setup step)."""
        result = self.apply(revision)
        assert result.returncode == 0, describe_result(result)

    def start_apply(self, revision: str, hold_seconds: int) -> subprocess.Popen:
        """Start an apply in the background; it holds the state lock while it sleeps."""
        arguments = self.apply_arguments(revision, hold_seconds)
        command = ["terraform"] + arguments
        full_environment = dict(os.environ)
        full_environment.update(self.environment)
        full_environment["TF_IN_AUTOMATION"] = "1"
        return subprocess.Popen(
            command,
            cwd=self.directory,
            env=full_environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def state_list(self) -> list[str]:
        """Return the addresses in this probe's state; fails the test on error."""
        result = self.terraform(["state", "list"])
        assert result.returncode == 0, describe_result(result)
        return result.stdout.split()

    def destroy(self) -> subprocess.CompletedProcess:
        """Run terraform destroy for this probe root."""
        return self.terraform(
            ["destroy", "-auto-approve", "-input=false", "-lock-timeout=0s"]
        )


def remove_probe_root(probe: ProbeRoot, s3_admin: object) -> None:
    """Tear down a probe root completely (test plan TC44).

    Destroys its resource if Terraform is set up, deletes every version and
    delete marker under its own prefix only (as admin, because the
    engineering role has no version rights), and removes its temp directory.
    """
    if probe.is_initialised and probe.directory.exists():
        # Wait for any lock left by an interrupted run instead of failing at once.
        probe.terraform(
            ["destroy", "-auto-approve", "-input=false", "-lock-timeout=120s"]
        )
    delete_every_version(s3_admin, probe.prefix)
    shutil.rmtree(probe.directory, ignore_errors=True)


class ProbeRoots:
    """Creates probe roots for tests and removes them all when the session ends."""

    def __init__(
        self,
        s3_admin: object,
        fixture_directory: Path = STATE_PROBE_DIR,
        key_prefix: str = PROBE_KEY_PREFIX,
    ) -> None:
        """Start with no probe roots and a fresh temp parent directory."""
        self.s3_admin = s3_admin
        self.fixture_directory = fixture_directory
        self.key_prefix = key_prefix
        self.parent_directory = Path(tempfile.mkdtemp(prefix="abc-3-state-probe-"))
        self.created: list[ProbeRoot] = []

    def create(self) -> ProbeRoot:
        """Return a new, not yet initialised probe root."""
        probe = ProbeRoot(
            self.parent_directory, self.fixture_directory, self.key_prefix
        )
        self.created.append(probe)
        return probe

    def create_applied(self, revision: str = "1") -> ProbeRoot:
        """Return a probe root that has been initialised and applied once."""
        probe = self.create()
        probe.init_or_fail()
        probe.apply_or_fail(revision)
        return probe

    def remove_all(self) -> None:
        """Tear down every probe root created in this session."""
        for probe in self.created:
            remove_probe_root(probe, self.s3_admin)
        shutil.rmtree(self.parent_directory, ignore_errors=True)


def wait_for_object(s3_client: object, key: str, timeout_seconds: int) -> bool:
    """Poll until an object exists; return whether it appeared in time."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        listing = s3_client.list_objects_v2(Bucket=STATE_BUCKET, Prefix=key)
        for item in listing.get("Contents", []):
            if item["Key"] == key:
                return True
        time.sleep(1)
    return False


def find_permissions_boundary_arn(iam_client: object) -> str:
    """Find the ARN of FND-3's engineering permissions boundary by name."""
    paginator = iam_client.get_paginator("list_policies")
    for page in paginator.paginate(Scope="Local"):
        for policy in page["Policies"]:
            if policy["PolicyName"] == ENGINEERING_BOUNDARY_NAME:
                return policy["Arn"]
    raise AssertionError(f"policy {ENGINEERING_BOUNDARY_NAME} not found in the account")


def delete_role_if_present(iam_client: object, role_name: str) -> None:
    """Delete a test-owned probe role and its inline policies if it exists."""
    try:
        policy_names = iam_client.list_role_policies(RoleName=role_name)["PolicyNames"]
    except iam_client.exceptions.NoSuchEntityException:
        return
    for policy_name in policy_names:
        iam_client.delete_role_policy(RoleName=role_name, PolicyName=policy_name)
    iam_client.delete_role(RoleName=role_name)


def create_probe_role(
    iam_client: object,
    role_name: str,
    role_path: str,
    account_id: str,
    boundary_arn: str | None,
    access_policy: dict | None = None,
    access_policy_name: str = PROBE_ROLE_POLICY_NAME,
) -> str:
    """Create a probe role that is granted state access by its own policy; return its
    ARN.

    It trusts only the account root, so nobody actually assumes it; it exists
    only to be simulated against the bucket policy. Pass access_policy to grant
    something other than state access.
    """
    trust_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"AWS": f"arn:aws:iam::{account_id}:root"},
                "Action": "sts:AssumeRole",
            }
        ],
    }
    if access_policy is None:
        access_policy = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": ["s3:GetObject", "s3:PutObject"],
                    "Resource": f"arn:aws:s3:::{STATE_BUCKET}/*",
                }
            ],
        }
    tags = []
    for tag_key, tag_value in COST_TAGS.items():
        tags.append({"Key": tag_key, "Value": tag_value})
    if boundary_arn is None:
        response = iam_client.create_role(
            RoleName=role_name,
            Path=role_path,
            AssumeRolePolicyDocument=json.dumps(trust_policy),
            Tags=tags,
        )
    else:
        response = iam_client.create_role(
            RoleName=role_name,
            Path=role_path,
            AssumeRolePolicyDocument=json.dumps(trust_policy),
            PermissionsBoundary=boundary_arn,
            Tags=tags,
        )
    iam_client.put_role_policy(
        RoleName=role_name,
        PolicyName=access_policy_name,
        PolicyDocument=json.dumps(access_policy),
    )
    return response["Role"]["Arn"]
