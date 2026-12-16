"""Offline checks of the KMS key's Terraform code (ABC-4).

These need no AWS credentials. Test names carry the test-plan case ID
(docs/stories/ABC-4/test-plan.md), or the design section for the extra checks
in docs/stories/ABC-4/design.md.
"""

import os
import re
from pathlib import Path

import pytest
from infra_support import (
    FOUNDATION_DIR,
    INFRA_DIR,
    KEY_LOOKUP_DIR,
    NETWORK_LOOKUP_DIR,
    REPO_ROOT,
    describe_result,
    find_terraform_roots,
    load_root,
    relative_to_infra,
    root_named_blocks,
    root_resources,
    run_command,
    run_terraform,
    terraform_files,
)
from kms_support import (
    KEY_ALIAS,
    KEY_ALIAS_NAME,
    LOG_GROUP_PREFIXES,
    require_foundation_root,
    resolve_variables,
)

# Set during any nested `make test`, whichever story's test started it, so the
# nested run does not start another one.
from test_terraform_config import NESTED_MAKE_TEST_VARIABLE

# A key ID is a UUID, or "mrk-" and 32 hex digits for a multi-Region key.
HARD_CODED_KEY = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|mrk-[0-9a-f]{32}"
    r"|arn:[^\s\"]*:kms:[^\s\"]*:key/[0-9a-zA-Z]",
    re.IGNORECASE,
)
PYTEST_RESULT_LINE = re.compile(
    r"^infra/tests/(\S+\.py)::(.+?) (PASSED|FAILED|SKIPPED|ERROR)", re.MULTILINE
)
ABC_3_OFFLINE_TESTS = "test_terraform_config.py"
ABC_4_AWS_TESTS = "test_kms_key_aws.py"
# The provider is released for each platform with its own "h1:" hash.
LOCK_FILE_PLATFORM_COUNT = 3


def foundation_resource(resource_type: str, resource_name: str) -> dict:
    """Return one resource of the foundation root with variable defaults filled in."""
    require_foundation_root()
    foundation = load_root(FOUNDATION_DIR)
    variables = root_named_blocks(foundation, "variable")
    for found_type, found_name, body in root_resources(foundation):
        if found_type == resource_type and found_name == resource_name:
            resolved = {}
            for argument, value in body.items():
                resolved[argument] = resolve_variables(value, variables)
            return resolved
    raise AssertionError(f"infra/foundation has no {resource_type}.{resource_name}")


# Framework note: a module-scoped fixture runs once and is shared by this file's tests.
@pytest.fixture(scope="module")
def plugin_cache(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """Environment that makes Terraform download the AWS provider only once."""
    cache_directory = tmp_path_factory.mktemp("terraform-plugin-cache")
    return {"TF_PLUGIN_CACHE_DIR": str(cache_directory)}


@pytest.fixture(scope="module")
def make_test_output(plugin_cache: dict[str, str]) -> dict[str, object]:
    """Run `make test` once with no AWS credentials; return its exit code and output."""
    if os.environ.get(NESTED_MAKE_TEST_VARIABLE) == "1":
        pytest.skip("already running inside a test's `make test`")
    environment = {
        NESTED_MAKE_TEST_VARIABLE: "1",
        # Name every test and its outcome in the output.
        "PYTEST_ADDOPTS": "-v",
        "AWS_CONFIG_FILE": os.devnull,
        "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
        "AWS_EC2_METADATA_DISABLED": "true",
    }
    environment.update(plugin_cache)
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.delenv("ABC_RUN_AWS_TESTS", raising=False)
        for variable_name in list(os.environ):
            if variable_name.startswith("AWS_"):
                monkeypatch.delenv(variable_name)
        result = run_command(
            ["make", "test"], REPO_ROOT, environment, timeout_seconds=1800
        )
    return {"exit_code": result.returncode, "output": result.stdout + result.stderr}


def outcomes_in_file(output: str, file_name: str) -> dict[str, str]:
    """Map each test of one file to its outcome in verbose pytest output."""
    outcomes = {}
    for match in PYTEST_RESULT_LINE.finditer(output):
        if match.group(1) == file_name:
            outcomes[match.group(2)] = match.group(3)
    assert outcomes, f"no {file_name} results in:\n{output}"
    return outcomes


# --- AC7 / AC8 ---------------------------------------------------------------


def test_tc31_no_hard_coded_kms_key_id_or_arn() -> None:
    """No .tf file under infra/ names a KMS key by its ID or ARN."""
    require_foundation_root()
    offending = []

    for path in terraform_files(INFRA_DIR):
        for match in HARD_CODED_KEY.finditer(path.read_text()):
            offending.append(f"{path.relative_to(REPO_ROOT)}: {match.group(0)}")

    assert offending == []


def test_tc33_only_the_foundation_root_declares_the_key_and_its_alias() -> None:
    """One root declares the alias and the key it points to: long-lived foundation."""
    require_foundation_root()
    roots_with_alias = []
    roots_with_key = []

    for root in find_terraform_roots():
        root_config = load_root(root)
        variables = root_named_blocks(root_config, "variable")
        for resource_type, resource_name, body in root_resources(root_config):
            if resource_type == "aws_kms_alias":
                if resolve_variables(body.get("name"), variables) == KEY_ALIAS:
                    roots_with_alias.append(relative_to_infra(root))
            if resource_type == "aws_kms_key" and resource_name == "core_banking":
                roots_with_key.append(relative_to_infra(root))

    assert roots_with_alias == ["foundation"]
    assert roots_with_key == ["foundation"]


def test_tc33_alias_points_to_the_core_banking_key() -> None:
    """The alias targets aws_kms_key.core_banking in the same root."""
    alias = foundation_resource("aws_kms_alias", "core_banking")

    assert alias["name"] == KEY_ALIAS
    assert "aws_kms_key.core_banking." in alias["target_key_id"]


# --- AC8a --------------------------------------------------------------------


def test_tc34_deletion_window_is_explicitly_30_days() -> None:
    """The key sets deletion_window_in_days to exactly 30."""
    key = foundation_resource("aws_kms_key", "core_banking")

    assert key.get("deletion_window_in_days") == 30


# --- AC9 ---------------------------------------------------------------------


def test_tc36_terraform_fmt_check_passes_for_every_root() -> None:
    """`terraform fmt -check -recursive` reports no changes anywhere in infra/."""
    require_foundation_root()

    result = run_terraform(["fmt", "-check", "-recursive"], INFRA_DIR)

    assert result.returncode == 0, describe_result(result)


def test_tc36_init_without_backend_and_validate_pass_in_every_root(
    plugin_cache: dict[str, str], tmp_path: Path
) -> None:
    """`init -backend=false` and `validate` exit 0 in every root."""
    require_foundation_root()

    for root in find_terraform_roots():
        # Keep Terraform's working data out of the repo.
        data_directory = tmp_path / relative_to_infra(root).replace("/", "-")
        environment = {"TF_DATA_DIR": str(data_directory)}
        environment.update(plugin_cache)
        init_result = run_terraform(
            ["init", "-backend=false", "-input=false", "-lockfile=readonly"],
            root,
            environment,
        )
        assert init_result.returncode == 0, describe_result(init_result)
        validate_result = run_terraform(["validate"], root, environment)
        assert validate_result.returncode == 0, describe_result(validate_result)


# Framework note: @pytest.mark.parametrize runs the test once per value in the
# list, passing it in as the named parameter; ids name each run in the output.
@pytest.mark.parametrize(
    "root",
    [FOUNDATION_DIR, KEY_LOOKUP_DIR, NETWORK_LOOKUP_DIR],
    ids=["foundation", "key_lookup", "network_lookup"],
)
def test_tc36_provider_lock_file_is_committed_for_all_platforms(root: Path) -> None:
    """The root commits a lock file covering the three platforms in infra/README.md."""
    lock_file = root / ".terraform.lock.hcl"

    result = run_command(
        ["git", "ls-files", "--error-unmatch", str(lock_file)], REPO_ROOT
    )

    assert result.returncode == 0, describe_result(result)
    assert lock_file.read_text().count('"h1:') >= LOCK_FILE_PLATFORM_COUNT


# --- ABC-3 regression --------------------------------------------------------


def test_tc39_abc_3_offline_tests_pass_with_the_new_roots(
    make_test_output: dict[str, object],
) -> None:
    """Every ABC-3 offline test still passes with the new root and fixture present."""
    require_foundation_root()

    outcomes = outcomes_in_file(make_test_output["output"], ABC_3_OFFLINE_TESTS)

    not_passed = []
    for test_name, outcome in outcomes.items():
        if outcome != "PASSED":
            not_passed.append(f"{test_name}: {outcome}")
    # The only skip is the guard that stops `make test` starting itself again.
    assert not_passed == ["test_tc43_make_test_passes: SKIPPED"]


def test_tc40_make_test_passes_without_credentials_and_validates_foundation(
    make_test_output: dict[str, object],
) -> None:
    """`make test` exits 0 with no AWS credentials and validates the new root."""
    output = make_test_output["output"]

    assert make_test_output["exit_code"] == 0, output
    assert "terraform validate: infra/foundation\n" in output


def test_tc40_every_abc_4_aws_test_is_skipped_in_make_test(
    make_test_output: dict[str, object],
) -> None:
    """`make test` skips every ABC-4 real-AWS test when the run has not opted in."""
    outcomes = outcomes_in_file(make_test_output["output"], ABC_4_AWS_TESTS)

    assert set(outcomes.values()) == {"SKIPPED"}


def test_tc40_make_lint_passes() -> None:
    """`make lint` exits 0 with the new root and tests present."""
    require_foundation_root()

    result = run_command(["make", "lint"], REPO_ROOT)

    assert result.returncode == 0, describe_result(result)


# --- Extra checks from the design --------------------------------------------


def test_design_3_1_key_settings() -> None:
    """The key is symmetric, rotates yearly and says what it protects."""
    key = foundation_resource("aws_kms_key", "core_banking")

    assert key.get("key_usage") == "ENCRYPT_DECRYPT"
    assert key.get("customer_master_key_spec") == "SYMMETRIC_DEFAULT"
    assert key.get("enable_key_rotation") is True
    assert key.get("rotation_period_in_days") == 365
    assert "core-banking" in key.get("description", "").lower().replace(" ", "-")


def test_design_3_1_variable_defaults_and_outputs() -> None:
    """The root's variables have the contract's defaults, and both outputs exist."""
    require_foundation_root()
    foundation = load_root(FOUNDATION_DIR)

    variables = root_named_blocks(foundation, "variable")
    outputs = root_named_blocks(foundation, "output")

    assert variables["kms_key_alias"]["default"] == KEY_ALIAS_NAME
    assert variables["kms_log_group_prefixes"]["default"] == LOG_GROUP_PREFIXES
    assert "kms_key_arn" in outputs
    assert "kms_key_alias" in outputs


@pytest.mark.parametrize("resource_type", ["aws_kms_key", "aws_kms_alias"])
def test_design_3_6_terraform_cannot_destroy(resource_type: str) -> None:
    """The key and its alias both have prevent_destroy = true."""
    resource = foundation_resource(resource_type, "core_banking")

    lifecycle_blocks = resource.get("lifecycle", [])

    assert lifecycle_blocks, f"{resource_type}.core_banking has no lifecycle block"
    assert lifecycle_blocks[0].get("prevent_destroy") is True
