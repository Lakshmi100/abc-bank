"""Shared constants and helpers for the ABC-3 infrastructure tests.

Holds the values the design fixes (bucket name, region, cost tags, paths),
a reader that turns Terraform files into plain Python dictionaries, and a
small wrapper for running the terraform command line.
"""

import os
import re
import subprocess
from pathlib import Path

import hcl2

REPO_ROOT = Path(__file__).resolve().parents[2]
INFRA_DIR = REPO_ROOT / "infra"
BOOTSTRAP_DIR = INFRA_DIR / "bootstrap"
INFRA_TESTS_DIR = INFRA_DIR / "tests"
STATE_PROBE_DIR = INFRA_TESTS_DIR / "fixtures" / "state_probe"
FOUNDATION_DIR = INFRA_DIR / "foundation"
KEY_LOOKUP_DIR = INFRA_TESTS_DIR / "fixtures" / "key_lookup"
NETWORK_LOOKUP_DIR = INFRA_TESTS_DIR / "fixtures" / "network_lookup"
README_PATH = INFRA_DIR / "README.md"
MAKEFILE_PATH = REPO_ROOT / "Makefile"

STATE_BUCKET = "abc-bank-offers-platform"
REGION = "us-east-1"
BOOTSTRAP_STATE_KEY = "bootstrap/terraform.tfstate"
# A key a later root would use (design 3.2 key rule), for the simulator checks.
SAMPLE_ROOT_STATE_KEY = "core-banking-db/terraform.tfstate"
PROBE_KEY_PREFIX = "tests/abc-3/"

COST_TAGS = {
    "data-product": "abc-bank",
    "environment": "dev",
    "owner": "Lakshmi100",
    "cost-center": "offers-platform-portfolio",
}

REQUIRED_TERRAFORM_VERSION = ">= 1.10, < 2.0"
REQUIRED_AWS_PROVIDER_SOURCE = "hashicorp/aws"
REQUIRED_AWS_PROVIDER_VERSION = "~> 6.0"

# Backend arguments design 3.2 forbids in every root.
FORBIDDEN_BACKEND_ARGUMENTS = [
    "dynamodb_table",
    "profile",
    "role_arn",
    "access_key",
    "secret_key",
    "kms_key_id",
]

TWELVE_DIGIT_NUMBER = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])")


def strip_quotes(text: str) -> str:
    """Remove the double quotes python-hcl2 5+ keeps around strings."""
    is_quoted = len(text) >= 2 and text.startswith('"') and text.endswith('"')
    if is_quoted:
        return text[1:-1]
    return text


def normalize_hcl(value: object) -> object:
    """Return a copy of parsed HCL with quotes stripped and parser markers removed.

    Different python-hcl2 versions quote strings and block labels differently;
    this gives the tests one shape to work with.
    """
    if isinstance(value, dict):
        normalized = {}
        for key, item in value.items():
            if key == "__is_block__":
                continue
            normalized[strip_quotes(key)] = normalize_hcl(item)
        return normalized
    if isinstance(value, list):
        return [normalize_hcl(item) for item in value]
    if isinstance(value, str):
        return strip_quotes(value)
    return value


def terraform_files(directory: Path) -> list[Path]:
    """List every .tf file under a directory, skipping .terraform/ working folders."""
    found = []
    for path in sorted(directory.rglob("*.tf")):
        if ".terraform" in path.parts:
            continue
        found.append(path)
    return found


def find_terraform_roots() -> list[Path]:
    """List every directory under infra/ that holds .tf files (each one is a root)."""
    roots = set()
    for path in terraform_files(INFRA_DIR):
        roots.add(path.parent)
    return sorted(roots)


def relative_to_infra(root: Path) -> str:
    """Return a root's path relative to infra/, with forward slashes."""
    relative_path = root.relative_to(INFRA_DIR)
    return relative_path.as_posix()


def is_test_fixture(root: Path) -> bool:
    """Say whether a root is a test fixture under infra/tests/."""
    return INFRA_TESTS_DIR in root.parents


def require_bootstrap_root() -> None:
    """Fail clearly when infra/bootstrap/ has no Terraform files yet."""
    bootstrap_files = []
    if BOOTSTRAP_DIR.is_dir():
        bootstrap_files = terraform_files(BOOTSTRAP_DIR)
    assert bootstrap_files, f"{BOOTSTRAP_DIR} has no .tf files"


def load_root(root: Path) -> dict[str, list]:
    """Parse every .tf file directly in a root and merge the top-level blocks.

    The result maps a block kind ("terraform", "resource", "variable", ...) to
    the list of those blocks across all files of the root.
    """
    merged: dict[str, list] = {}
    for path in sorted(root.glob("*.tf")):
        with path.open() as tf_file:
            parsed = hcl2.load(tf_file)
        normalized = normalize_hcl(parsed)
        for block_kind, blocks in normalized.items():
            if block_kind not in merged:
                merged[block_kind] = []
            merged[block_kind].extend(blocks)
    return merged


def root_resources(root_config: dict[str, list]) -> list[tuple[str, str, dict]]:
    """Return (resource type, resource name, body) for every resource in a root."""
    resources = []
    for block in root_config.get("resource", []):
        for resource_type, named_bodies in block.items():
            for resource_name, body in named_bodies.items():
                resources.append((resource_type, resource_name, body))
    return resources


def root_named_blocks(root_config: dict[str, list], block_kind: str) -> dict[str, dict]:
    """Return a name-to-body map for labelled blocks such as variable or output."""
    named = {}
    for block in root_config.get(block_kind, []):
        for name, body in block.items():
            named[name] = body
    return named


def root_providers(root_config: dict[str, list]) -> list[tuple[str, dict]]:
    """Return (provider name, body) for every provider block in a root."""
    providers = []
    for block in root_config.get("provider", []):
        for provider_name, body in block.items():
            providers.append((provider_name, body))
    return providers


def root_backends(root_config: dict[str, list]) -> list[tuple[str, dict]]:
    """Return (backend type, settings) for every backend block in a root."""
    backends = []
    for terraform_block in root_config.get("terraform", []):
        for backend_block in terraform_block.get("backend", []):
            for backend_type, settings in backend_block.items():
                backends.append((backend_type, settings))
    return backends


def root_required_providers(root_config: dict[str, list]) -> dict[str, dict]:
    """Return the merged required_providers map of a root."""
    required = {}
    for terraform_block in root_config.get("terraform", []):
        for providers_block in terraform_block.get("required_providers", []):
            for provider_name, settings in providers_block.items():
                required[provider_name] = settings
    return required


def root_required_versions(root_config: dict[str, list]) -> list[str]:
    """Return every required_version setting found in a root."""
    versions = []
    for terraform_block in root_config.get("terraform", []):
        if "required_version" in terraform_block:
            versions.append(terraform_block["required_version"])
    return versions


def run_command(
    command: list[str],
    working_directory: Path,
    environment: dict[str, str] | None = None,
    timeout_seconds: int = 900,
) -> subprocess.CompletedProcess:
    """Run a command and capture its output as text; never raises on a non-zero exit."""
    full_environment = dict(os.environ)
    if environment is not None:
        full_environment.update(environment)
    return subprocess.run(
        command,
        cwd=working_directory,
        env=full_environment,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        check=False,
    )


def run_terraform(
    arguments: list[str],
    working_directory: Path,
    environment: dict[str, str] | None = None,
    timeout_seconds: int = 900,
) -> subprocess.CompletedProcess:
    """Run terraform non-interactively in a directory and capture its output."""
    terraform_environment = {"TF_IN_AUTOMATION": "1", "TF_INPUT": "0"}
    if environment is not None:
        terraform_environment.update(environment)
    command = ["terraform"] + arguments
    return run_command(
        command, working_directory, terraform_environment, timeout_seconds
    )


def describe_result(result: subprocess.CompletedProcess) -> str:
    """Format a command result for an assertion message."""
    return (
        f"exit {result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
