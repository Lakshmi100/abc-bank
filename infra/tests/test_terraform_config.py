"""Offline checks of the Terraform code, the README and the build files (ABC-3).

These need no AWS credentials. They read the repo, parse Terraform with
python-hcl2, and run `terraform fmt` / `terraform validate` with no backend.
They cover every root under infra/, so later roots are checked too.
Test names carry the test-plan case ID (docs/stories/ABC-3/test-plan.md).
"""

import os
from pathlib import Path

import pytest
from infra_support import (
    BOOTSTRAP_DIR,
    BOOTSTRAP_STATE_KEY,
    COST_TAGS,
    FORBIDDEN_BACKEND_ARGUMENTS,
    FOUNDATION_DIR,
    INFRA_DIR,
    KEY_LOOKUP_DIR,
    MAKEFILE_PATH,
    NETWORK_LOOKUP_DIR,
    README_PATH,
    REGION,
    REPO_ROOT,
    REQUIRED_AWS_PROVIDER_SOURCE,
    REQUIRED_AWS_PROVIDER_VERSION,
    REQUIRED_TERRAFORM_VERSION,
    STATE_BUCKET,
    STATE_PROBE_DIR,
    TWELVE_DIGIT_NUMBER,
    describe_result,
    find_terraform_roots,
    is_test_fixture,
    load_root,
    relative_to_infra,
    require_bootstrap_root,
    root_backends,
    root_named_blocks,
    root_providers,
    root_required_providers,
    root_required_versions,
    root_resources,
    run_command,
    run_terraform,
    terraform_files,
)

# Set while TC43 runs `make test`, so the nested pytest run does not start
# `make test` again (which would recurse for ever).
NESTED_MAKE_TEST_VARIABLE = "ABC_3_TC43_NESTED_MAKE_TEST"

# Bucket sub-resources that may name the state bucket; only bootstrap may own them.
STATE_BUCKET_RESOURCE_PREFIX = "aws_s3_bucket"

# Resource types that would create IAM users, long-lived keys or public access.
FORBIDDEN_RESOURCE_TYPES = [
    "aws_iam_user",
    "aws_iam_access_key",
    "aws_iam_user_login_profile",
]
PUBLIC_ACL_VALUES = ["public-read", "public-read-write", "authenticated-read"]


def read_readme() -> str:
    """Return infra/README.md, failing clearly if it does not exist."""
    assert README_PATH.is_file(), f"{README_PATH} does not exist"
    return README_PATH.read_text()


def roots_with_bootstrap() -> list:
    """Return every Terraform root under infra/, after checking bootstrap exists."""
    require_bootstrap_root()
    return find_terraform_roots()


def single_s3_backend(root_config: dict, root_name: str) -> dict:
    """Return a root's only backend block, checking it is of type s3."""
    backends = root_backends(root_config)
    assert len(backends) == 1, (
        f"{root_name}: expected one backend block, found {len(backends)}"
    )
    backend_type, settings = backends[0]
    assert backend_type == "s3", f"{root_name}: backend is {backend_type!r}, not 's3'"
    return settings


# --- AC1 -----------------------------------------------------------------


def test_tc02_readme_exists_and_names_bootstrap_root() -> None:
    """infra/README.md exists and points at the infra/bootstrap/ root."""
    readme = read_readme()

    assert "infra/bootstrap" in readme


def test_tc02_readme_gives_commands_to_create_the_bucket() -> None:
    """The README gives the init and apply commands that create the bucket."""
    readme = read_readme()

    assert "terraform init" in readme
    assert "terraform apply" in readme
    assert STATE_BUCKET in readme


def test_tc02_readme_gives_step_moving_bootstrap_state_into_bucket() -> None:
    """The README has the step that migrates bootstrap state into the bucket."""
    readme = read_readme()

    assert "-migrate-state" in readme
    assert "terraform state list" in readme


def test_tc02_readme_gives_backend_settings_for_other_roots() -> None:
    """The README gives the backend block for other roots: bucket, key, region, lock."""
    readme = read_readme()

    assert 'backend "s3"' in readme
    assert STATE_BUCKET in readme
    assert "/terraform.tfstate" in readme
    assert REGION in readme
    assert "use_lockfile" in readme


def test_tc02_readme_has_restore_recovery_state_rules_and_cost_sections() -> None:
    """The README covers restore, recovery, state rules and cost (design 3.5)."""
    readme = read_readme()
    readme_lower = readme.lower()

    assert "list-object-versions" in readme
    assert "copy-object" in readme
    assert "recovery" in readme_lower
    assert "organizationaccountaccessrole" in readme_lower
    assert "secret" in readme_lower
    assert "cost" in readme_lower


def test_tc04_bootstrap_provider_and_backend_region_is_us_east_1() -> None:
    """Bootstrap's AWS provider and backend both use us-east-1."""
    require_bootstrap_root()
    bootstrap = load_root(BOOTSTRAP_DIR)

    providers = root_providers(bootstrap)
    backend = single_s3_backend(bootstrap, "bootstrap")

    aws_providers = []
    for provider_name, body in providers:
        if provider_name == "aws":
            aws_providers.append(body)
    assert aws_providers, "bootstrap declares no aws provider"
    for body in aws_providers:
        assert body.get("region") == REGION
    assert backend.get("region") == REGION


def test_tc04_no_account_id_literal_in_any_terraform_file() -> None:
    """No 12-digit account ID literal appears in any .tf file under infra/."""
    require_bootstrap_root()
    offending = []

    for path in terraform_files(INFRA_DIR):
        text = path.read_text()
        for match in TWELVE_DIGIT_NUMBER.finditer(text):
            offending.append(f"{path.relative_to(REPO_ROOT)}: {match.group(0)}")

    assert offending == []


# --- AC2 / AC2a ---------------------------------------------------------------


def test_tc05_probe_fixture_has_no_aws_provider_or_aws_resources() -> None:
    """The throwaway root creates nothing in AWS: nothing billable or taggable."""
    probe = load_root(STATE_PROBE_DIR)

    providers = root_providers(probe)
    required_providers = root_required_providers(probe)
    resources = root_resources(probe)

    assert providers == []
    assert "aws" not in required_providers
    resource_types = [resource[0] for resource in resources]
    assert resource_types == ["terraform_data"]


def test_tc09_no_state_terraform_dirs_or_tfvars_are_tracked() -> None:
    """git tracks no state files, .terraform/ folders or .tfvars files."""
    result = run_command(["git", "ls-files"], REPO_ROOT)
    assert result.returncode == 0, describe_result(result)
    tracked = result.stdout.splitlines()

    offending = []
    for path in tracked:
        name = path.split("/")[-1]
        is_state = ".tfstate" in name
        is_terraform_dir = ".terraform/" in path
        is_tfvars = name.endswith(".tfvars") or name.endswith(".tfvars.json")
        if is_state or is_terraform_dir or is_tfvars:
            offending.append(path)

    assert offending == []


def test_tc09_gitignore_excludes_state_and_terraform_dirs() -> None:
    """.gitignore excludes *.tfstate, *.tfstate.* and .terraform/."""
    gitignore_lines = (REPO_ROOT / ".gitignore").read_text().splitlines()

    assert "*.tfstate" in gitignore_lines
    assert "*.tfstate.*" in gitignore_lines
    assert ".terraform/" in gitignore_lines


def test_tc10_bootstrap_uses_s3_backend_with_documented_bucket_region_and_key() -> None:
    """Bootstrap uses backend "s3" with the state bucket, us-east-1 and its own key."""
    require_bootstrap_root()
    bootstrap = load_root(BOOTSTRAP_DIR)

    backend = single_s3_backend(bootstrap, "bootstrap")

    assert backend.get("bucket") == STATE_BUCKET
    assert backend.get("region") == REGION
    assert backend.get("key") == BOOTSTRAP_STATE_KEY


def test_tc10_readme_names_the_same_bucket_as_bootstrap_backend() -> None:
    """The bucket named in the README is the bucket in bootstrap's backend."""
    require_bootstrap_root()
    readme = read_readme()
    bootstrap = load_root(BOOTSTRAP_DIR)

    backend = single_s3_backend(bootstrap, "bootstrap")

    assert backend.get("bucket") in readme


def test_tc10_bootstrap_bucket_name_variable_defaults_to_state_bucket() -> None:
    """Bootstrap's state_bucket_name defaults to the backend bucket name."""
    require_bootstrap_root()
    bootstrap = load_root(BOOTSTRAP_DIR)

    variables = root_named_blocks(bootstrap, "variable")
    backend = single_s3_backend(bootstrap, "bootstrap")

    assert "state_bucket_name" in variables
    assert variables["state_bucket_name"].get("default") == STATE_BUCKET
    assert backend.get("bucket") == STATE_BUCKET


def test_tc11_every_root_uses_s3_backend_with_bucket_region_lockfile_and_encrypt() -> (
    None
):
    """Every root under infra/ has backend "s3" with the bucket, us-east-1, use_lockfile
    and encrypt.
    """
    problems = []

    for root in roots_with_bootstrap():
        name = relative_to_infra(root)
        settings = single_s3_backend(load_root(root), name)
        if settings.get("bucket") != STATE_BUCKET:
            problems.append(f"{name}: bucket {settings.get('bucket')!r}")
        if settings.get("region") != REGION:
            problems.append(f"{name}: region {settings.get('region')!r}")
        if settings.get("use_lockfile") is not True:
            problems.append(f"{name}: use_lockfile is not true")
        if settings.get("encrypt") is not True:
            problems.append(f"{name}: encrypt is not true")

    assert problems == []


def test_tc11_no_root_uses_a_forbidden_backend_argument() -> None:
    """No backend sets any argument design 3.2 forbids (dynamodb_table, profile...)."""
    problems = []

    for root in roots_with_bootstrap():
        name = relative_to_infra(root)
        settings = single_s3_backend(load_root(root), name)
        for argument in FORBIDDEN_BACKEND_ARGUMENTS:
            if argument in settings:
                problems.append(f"{name}: {argument}")

    assert problems == []


def test_tc11_every_root_key_follows_its_path_and_fixtures_have_no_key() -> None:
    """Each key is <path under infra/>/terraform.tfstate; fixtures set no key."""
    problems = []

    for root in roots_with_bootstrap():
        name = relative_to_infra(root)
        settings = single_s3_backend(load_root(root), name)
        key = settings.get("key")
        if is_test_fixture(root):
            if key is not None:
                problems.append(f"{name}: fixture sets key {key!r}")
        elif key != f"{name}/terraform.tfstate":
            problems.append(f"{name}: key {key!r}")

    assert problems == []


def test_tc11_no_two_roots_share_or_nest_a_state_key() -> None:
    """State keys are unique, and no key sits inside another root's key prefix."""
    keys = []
    for root in roots_with_bootstrap():
        settings = single_s3_backend(load_root(root), relative_to_infra(root))
        if settings.get("key") is not None:
            keys.append(settings["key"])

    problems = []
    for index, key in enumerate(keys):
        for other_index, other_key in enumerate(keys):
            if index == other_index:
                continue
            if key == other_key:
                problems.append(f"shared key {key}")
            other_prefix = other_key.rsplit("/", 1)[0] + "/"
            if key.startswith(other_prefix):
                problems.append(f"{key} is nested under {other_prefix}")

    assert problems == []


def test_tc11_every_root_pins_terraform_and_aws_provider_versions() -> None:
    """Every root requires Terraform ">= 1.10, < 2.0"; roots using AWS pin hashicorp/aws
    "~> 6.0".
    """
    problems = []

    for root in roots_with_bootstrap():
        name = relative_to_infra(root)
        root_config = load_root(root)
        versions = root_required_versions(root_config)
        if versions != [REQUIRED_TERRAFORM_VERSION]:
            problems.append(f"{name}: required_version {versions!r}")
        required_providers = root_required_providers(root_config)
        if not is_test_fixture(root):
            aws_requirement = required_providers.get("aws", {})
            if aws_requirement.get("source") != REQUIRED_AWS_PROVIDER_SOURCE:
                problems.append(f"{name}: aws source {aws_requirement.get('source')!r}")
            if aws_requirement.get("version") != REQUIRED_AWS_PROVIDER_VERSION:
                problems.append(
                    f"{name}: aws version {aws_requirement.get('version')!r}"
                )

    assert problems == []


# --- AC7 -------------------------------------------------------------------


def test_tc28_cost_tags_default_has_the_four_exact_values() -> None:
    """Every non-fixture root's cost_tags default is exactly the four AGENTS.md tags."""
    problems = []

    for root in roots_with_bootstrap():
        if is_test_fixture(root):
            continue
        name = relative_to_infra(root)
        variables = root_named_blocks(load_root(root), "variable")
        if "cost_tags" not in variables:
            problems.append(f"{name}: no cost_tags variable")
        elif variables["cost_tags"].get("default") != COST_TAGS:
            problems.append(
                f"{name}: cost_tags default {variables['cost_tags'].get('default')!r}"
            )

    assert problems == []


def test_tc28_every_aws_provider_applies_cost_tags_as_default_tags() -> None:
    """Every aws provider block sets default_tags { tags = var.cost_tags }."""
    problems = []

    for root in roots_with_bootstrap():
        name = relative_to_infra(root)
        for provider_name, body in root_providers(load_root(root)):
            if provider_name != "aws":
                continue
            default_tags_blocks = body.get("default_tags", [])
            tag_values = []
            for block in default_tags_blocks:
                tag_values.append(block.get("tags"))
            if tag_values != ["${var.cost_tags}"]:
                problems.append(f"{name}: default_tags {tag_values!r}")

    assert problems == []


def test_tc28_no_resource_tags_override_a_cost_tag() -> None:
    """A resource's own tags are a literal map with no cost-tag key (ABC-5 design D3).

    Resources may set their own Name and similar tags, but none may set, and so
    override, one of the four cost tags from default_tags. A tags value that is
    not a literal map (a variable or a merge()) could hide a cost-tag key.
    """
    problems = []

    for root in roots_with_bootstrap():
        name = relative_to_infra(root)
        for resource_type, resource_name, body in root_resources(load_root(root)):
            if "tags" not in body:
                continue
            address = f"{name}: {resource_type}.{resource_name}"
            tags = body["tags"]
            if not isinstance(tags, dict):
                problems.append(f"{address} tags is not a literal map: {tags!r}")
                continue
            for tag_key in tags:
                if tag_key in COST_TAGS:
                    problems.append(f"{address} sets cost tag {tag_key}")

    assert problems == []


# --- AC8 -------------------------------------------------------------------


def test_tc38_bootstrap_bucket_cannot_be_destroyed_by_terraform() -> None:
    """The state bucket has prevent_destroy = true and force_destroy = false."""
    require_bootstrap_root()
    resources = root_resources(load_root(BOOTSTRAP_DIR))

    bucket_bodies = []
    for resource_type, resource_name, body in resources:
        if resource_type == "aws_s3_bucket" and resource_name == "state":
            bucket_bodies.append(body)

    assert len(bucket_bodies) == 1, "bootstrap has no aws_s3_bucket.state"
    bucket = bucket_bodies[0]
    assert bucket.get("force_destroy") is False
    lifecycle_blocks = bucket.get("lifecycle", [])
    assert lifecycle_blocks, "aws_s3_bucket.state has no lifecycle block"
    assert lifecycle_blocks[0].get("prevent_destroy") is True


def test_tc38_no_other_root_declares_the_state_bucket() -> None:
    """No root other than bootstrap declares the state bucket."""
    problems = []

    for root in roots_with_bootstrap():
        if root == BOOTSTRAP_DIR:
            continue
        name = relative_to_infra(root)
        for resource_type, resource_name, body in root_resources(load_root(root)):
            if not resource_type.startswith(STATE_BUCKET_RESOURCE_PREFIX):
                continue
            bucket_value = str(body.get("bucket", ""))
            if STATE_BUCKET in bucket_value or "state_bucket" in bucket_value:
                problems.append(f"{name}: {resource_type}.{resource_name}")

    assert problems == []


# --- AC9 -------------------------------------------------------------------


@pytest.mark.parametrize(
    "relative_path",
    ["infra/bootstrap", "infra/foundation", "infra/tests/fixtures"],
    ids=["bootstrap", "foundation", "fixtures"],
)
def test_tc41_terraform_fmt_check_passes(relative_path: str) -> None:
    """`terraform fmt -check -recursive` reports no formatting changes."""
    target = REPO_ROOT / relative_path
    assert target.is_dir(), f"{target} does not exist"

    result = run_terraform(["fmt", "-check", "-recursive", relative_path], REPO_ROOT)

    assert result.returncode == 0, describe_result(result)


# Framework note: @pytest.mark.parametrize runs the test once per value in the
# list, passing it in as the named parameter; ids name each run in the output.
@pytest.mark.parametrize(
    "root",
    [
        BOOTSTRAP_DIR,
        FOUNDATION_DIR,
        STATE_PROBE_DIR,
        KEY_LOOKUP_DIR,
        NETWORK_LOOKUP_DIR,
    ],
    ids=["bootstrap", "foundation", "state_probe", "key_lookup", "network_lookup"],
)
def test_tc42_terraform_init_without_backend_and_validate_pass(
    root: Path, tmp_path: Path
) -> None:
    """`terraform init -backend=false` then `terraform validate` both exit 0."""
    assert root.is_dir(), f"{root} does not exist"
    # Keep Terraform's working data out of the repo, and use the committed lock file as
    # is.
    environment = {"TF_DATA_DIR": str(tmp_path / "tf-data")}

    init_result = run_terraform(
        ["init", "-backend=false", "-input=false", "-lockfile=readonly"],
        root,
        environment,
    )
    assert init_result.returncode == 0, describe_result(init_result)
    validate_result = run_terraform(["validate"], root, environment)

    assert validate_result.returncode == 0, describe_result(validate_result)


def test_tc42_bootstrap_commits_provider_lock_file() -> None:
    """infra/bootstrap/.terraform.lock.hcl is committed (design 3.1)."""
    lock_file = BOOTSTRAP_DIR / ".terraform.lock.hcl"

    result = run_command(
        ["git", "ls-files", "--error-unmatch", str(lock_file)], REPO_ROOT
    )

    assert result.returncode == 0, describe_result(result)


def test_tc43_every_variable_and_output_has_a_description() -> None:
    """Every variable and output has a description, and every variable a type."""
    problems = []

    for root in roots_with_bootstrap():
        name = relative_to_infra(root)
        root_config = load_root(root)
        for variable_name, body in root_named_blocks(root_config, "variable").items():
            if not str(body.get("description", "")).strip():
                problems.append(f"{name}: variable {variable_name} has no description")
            if "type" not in body:
                problems.append(f"{name}: variable {variable_name} has no type")
        for output_name, body in root_named_blocks(root_config, "output").items():
            if not str(body.get("description", "")).strip():
                problems.append(f"{name}: output {output_name} has no description")

    assert problems == []


@pytest.mark.parametrize("target", ["test", "lint"])
def test_tc43_makefile_defines_target(target: str) -> None:
    """The Makefile defines the `test` and `lint` targets AGENTS.md requires."""
    assert MAKEFILE_PATH.is_file(), f"{MAKEFILE_PATH} does not exist"

    result = run_command(["make", "-n", target], REPO_ROOT)

    assert result.returncode == 0, describe_result(result)


def test_tc43_make_lint_passes() -> None:
    """`make lint` (ruff check, ruff format --check, terraform fmt -check) exits 0."""
    assert MAKEFILE_PATH.is_file(), f"{MAKEFILE_PATH} does not exist"

    result = run_command(["make", "lint"], REPO_ROOT)

    assert result.returncode == 0, describe_result(result)


def test_tc43_make_test_passes() -> None:
    """`make test` (terraform validate for every root, then pytest) exits 0."""
    if os.environ.get(NESTED_MAKE_TEST_VARIABLE) == "1":
        pytest.skip("already running inside TC43's `make test`")
    assert MAKEFILE_PATH.is_file(), f"{MAKEFILE_PATH} does not exist"

    result = run_command(
        ["make", "test"],
        REPO_ROOT,
        {NESTED_MAKE_TEST_VARIABLE: "1", "ABC_RUN_AWS_TESTS": "0"},
        timeout_seconds=1800,
    )

    assert result.returncode == 0, describe_result(result)


# --- Network and access ------------------------------------------------------


def test_tc45_no_iam_users_access_keys_or_public_bucket_settings() -> None:
    """No IAM users or access keys, no public ACL, no public-access block turned off."""
    problems = []

    for root in roots_with_bootstrap():
        name = relative_to_infra(root)
        for resource_type, resource_name, body in root_resources(load_root(root)):
            address = f"{name}: {resource_type}.{resource_name}"
            if resource_type in FORBIDDEN_RESOURCE_TYPES:
                problems.append(address)
            if body.get("acl") in PUBLIC_ACL_VALUES:
                problems.append(f"{address} has a public acl")
            if resource_type == "aws_s3_bucket_public_access_block":
                for setting in [
                    "block_public_acls",
                    "ignore_public_acls",
                    "block_public_policy",
                    "restrict_public_buckets",
                ]:
                    if body.get(setting) is not True:
                        problems.append(f"{address} {setting} is not true")

    assert problems == []


def test_tc45_bootstrap_has_public_access_block_for_the_bucket() -> None:
    """Bootstrap declares a public-access block for the state bucket."""
    require_bootstrap_root()
    resources = root_resources(load_root(BOOTSTRAP_DIR))

    resource_types = []
    for resource in resources:
        resource_types.append(resource[0])

    assert "aws_s3_bucket_public_access_block" in resource_types
