"""Offline checks of the private network's Terraform code (ABC-5).

These need no AWS credentials. They parse Terraform with python-hcl2, plan the
foundation root offline with `terraform test` (dummy credentials, unreachable
endpoints, data sources overridden) to read the endpoint policy, and run
`make test`, `make lint`, `terraform fmt` and `terraform validate`.

Test names carry the test-plan case ID (docs/stories/ABC-5/test-plan.md), or
the design section for the extra checks in docs/stories/ABC-5/design.md.
"""

import ast
import copy
import ipaddress
import os
import re
from pathlib import Path

import pytest
from infra_support import (
    COST_TAGS,
    FOUNDATION_DIR,
    INFRA_DIR,
    INFRA_TESTS_DIR,
    NETWORK_LOOKUP_DIR,
    REPO_ROOT,
    TWELVE_DIGIT_NUMBER,
    describe_result,
    find_terraform_roots,
    is_test_fixture,
    load_root,
    relative_to_infra,
    root_named_blocks,
    root_resources,
    run_command,
    run_terraform,
    terraform_files,
)
from kms_support import KEY_ALIAS_NAME, LOG_GROUP_PREFIXES
from network_support import (
    AWS_OWNED_BUCKET_SOURCES,
    AWS_OWNED_BUCKETS,
    FORBIDDEN_NETWORK_RESOURCE_TYPES,
    MIN_FREE_ADDRESSES,
    NETWORK_FILE,
    NETWORK_RESOURCE_TYPES,
    OFFLINE_ORGANIZATION_ID,
    OPEN_DESTINATIONS,
    PRIVATE_SUBNET_CIDRS,
    VPC_CIDR,
    VPC_NAME,
    aws_owned_bucket_names,
    aws_owned_bucket_problems,
    design_policy_problems,
    endpoint_policy_problems,
    evaluate_endpoint_policy_offline,
    every_data_source,
    require_network_root,
    usable_addresses,
)

# Set during any nested `make test`, whichever story's test started it, so the
# nested run does not start another one.
from test_terraform_config import NESTED_MAKE_TEST_VARIABLE

PYTEST_RESULT_LINE = re.compile(
    r"^infra/tests/(\S+\.py)::(.+?) (PASSED|FAILED|SKIPPED|ERROR)", re.MULTILINE
)
ABC_3_OFFLINE_TESTS = "test_terraform_config.py"
ABC_4_OFFLINE_TESTS = "test_kms_key_config.py"
ABC_5_AWS_TESTS = "test_network_aws.py"
REPLACED_ABC_3_TEST = "test_tc28_no_resource_sets_its_own_tags"
REPLACEMENT_ABC_3_TEST = "test_tc28_no_resource_tags_override_a_cost_tag"
# ABC-4 tests that read `make test` output; they skip inside a nested run.
ABC_4_MAKE_TEST_READERS = [
    "test_tc39_abc_3_offline_tests_pass_with_the_new_roots",
    "test_tc40_make_test_passes_without_credentials_and_validates_foundation",
    "test_tc40_every_abc_4_aws_test_is_skipped_in_make_test",
]

# An AWS network resource ID: a known prefix and 8 or 17 hex digits.
HARD_CODED_NETWORK_ID = re.compile(
    r"(?<![A-Za-z0-9-])(vpc|subnet|rtb|vpce|sg|acl|pl)-([0-9a-f]{17}|[0-9a-f]{8})"
    r"(?![0-9A-Za-z])"
)
DEFAULT_VPC_RESOURCE_TYPES = ["aws_default_vpc", "aws_default_subnet"]
DEFAULT_VPC_CREATE_CALLS = ["create_default_vpc", "create_default_subnet"]
DEFAULT_VPC_CREATE_COMMANDS = ["create-default-vpc", "create-default-subnet"]
INFRA_SCRIPTS_DIR = INFRA_DIR / "scripts"
UNCHANGED_FOUNDATION_FILES = [
    "kms.tf",
    "main.tf",
    "providers.tf",
    "versions.tf",
    "backend.tf",
    ".terraform.lock.hcl",
]
ROUTE_DESTINATION_ARGUMENTS = [
    "cidr_block",
    "destination_cidr_block",
    "ipv6_cidr_block",
    "destination_ipv6_cidr_block",
]


# --- helpers -----------------------------------------------------------------


def raw_foundation_resource(resource_type: str, resource_name: str) -> dict:
    """Return one foundation resource exactly as written (no defaults filled in)."""
    require_network_root()
    for found_type, found_name, body in root_resources(load_root(FOUNDATION_DIR)):
        if found_type == resource_type and found_name == resource_name:
            return body
    raise AssertionError(f"infra/foundation has no {resource_type}.{resource_name}")


def single_block(body: dict, block_name: str) -> list[dict]:
    """Return the nested blocks of one kind in a resource body (may be empty)."""
    blocks = body.get(block_name, [])
    assert isinstance(blocks, list), f"{block_name} is not a list of blocks: {blocks}"
    return blocks


def main_branch_text(path: Path) -> str | None:
    """Return a file's text on the main branch, or None if it is not there."""
    relative_path = path.relative_to(REPO_ROOT).as_posix()
    result = run_command(["git", "show", f"main:{relative_path}"], REPO_ROOT)
    if result.returncode != 0:
        return None
    return result.stdout


def parametrize_values(function: ast.FunctionDef) -> list[str]:
    """Return the source of every value in a function's parametrize lists."""
    values = []
    for decorator in function.decorator_list:
        if not isinstance(decorator, ast.Call):
            continue
        if not ast.unparse(decorator.func).endswith("mark.parametrize"):
            continue
        for argument in decorator.args[1:]:
            if isinstance(argument, (ast.List, ast.Tuple)):
                for element in argument.elts:
                    values.append(ast.unparse(element))
            else:
                values.append(ast.unparse(argument))
    return values


def function_without_decorators(function: ast.FunctionDef) -> str:
    """Return a function's source with its decorators left out."""
    function_copy = copy.deepcopy(function)
    function_copy.decorator_list = []
    return ast.unparse(function_copy)


def imported_names(tree: ast.Module) -> list[str]:
    """Return every name a module imports at its top level."""
    names = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.asname is None:
                    names.append(alias.name)
                else:
                    names.append(alias.asname)
    return names


def changes_that_are_not_additions(
    main_source: str, current_source: str, allowed_removals: list[str]
) -> list[str]:
    """List every change from main that is not an addition.

    A top-level function, class or assignment on main must still be there with
    the same code; a parametrize list may only gain values; imports may only
    be added. Names in allowed_removals may be removed.
    """
    main_tree = ast.parse(main_source)
    current_tree = ast.parse(current_source)
    current_functions = {}
    current_statements = []
    for node in current_tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            current_functions[node.name] = node
        elif not isinstance(node, (ast.Import, ast.ImportFrom)):
            current_statements.append(ast.unparse(node))
    problems = []
    for node in main_tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if not isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            if ast.unparse(node) not in current_statements:
                problems.append(f"changed or removed: {ast.unparse(node)[:80]}")
            continue
        if node.name in allowed_removals:
            continue
        if node.name not in current_functions:
            problems.append(f"removed: {node.name}")
            continue
        current = current_functions[node.name]
        if isinstance(node, ast.ClassDef):
            if ast.unparse(node) != ast.unparse(current):
                problems.append(f"changed: {node.name}")
            continue
        if function_without_decorators(node) != function_without_decorators(current):
            problems.append(f"changed: {node.name}")
        current_values = parametrize_values(current)
        for value in parametrize_values(node):
            if value not in current_values:
                problems.append(f"{node.name}: parameter {value} removed")
    current_imports = imported_names(current_tree)
    for name in imported_names(main_tree):
        if name not in current_imports:
            problems.append(f"import removed: {name}")
    return problems


def outcomes_in_file(output: str, file_name: str) -> dict[str, str]:
    """Map each test of one file to its outcome in verbose pytest output."""
    outcomes = {}
    for match in PYTEST_RESULT_LINE.finditer(output):
        if match.group(1) == file_name:
            outcomes[match.group(2)] = match.group(3)
    assert outcomes, f"no {file_name} results in:\n{output}"
    return outcomes


def python_files_to_scan() -> list[Path]:
    """Every Python file of the infra tests and scripts (TC28)."""
    files = []
    for directory in [INFRA_TESTS_DIR, INFRA_SCRIPTS_DIR]:
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*.py")):
            if ".ruff_cache" in path.parts or "__pycache__" in path.parts:
                continue
            files.append(path)
    return files


def default_vpc_creations(path: Path) -> list[str]:
    """List the calls in a Python file that would create a default VPC or subnet."""
    tree = ast.parse(path.read_text())
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        called = ast.unparse(node.func)
        for call_name in DEFAULT_VPC_CREATE_CALLS:
            if called.endswith(call_name):
                found.append(f"{path.name}:{node.lineno} calls {called}")
        for argument in node.args:
            for inner in ast.walk(argument):
                is_text = isinstance(inner, ast.Constant) and isinstance(
                    inner.value, str
                )
                if is_text and inner.value in DEFAULT_VPC_CREATE_COMMANDS:
                    found.append(f"{path.name}:{node.lineno} runs {inner.value}")
    return found


def routes_of(resource_type: str, body: dict) -> list[dict]:
    """Return the routes a resource declares: an aws_route, or inline route blocks."""
    if resource_type == "aws_route":
        return [body]
    if resource_type in ["aws_route_table", "aws_default_route_table"]:
        routes = body.get("route", [])
        if isinstance(routes, list):
            return routes
    return []


# Framework note: @pytest.fixture registers the function below as a fixture.
# A test that has a parameter with the same name receives what it returns.
# scope="module" means it is built once and shared by the tests in this file.
@pytest.fixture(scope="module")
def plugin_cache(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """Environment that makes Terraform download the AWS provider only once."""
    cache_directory = os.environ.get("TF_PLUGIN_CACHE_DIR")
    if cache_directory is None:
        cache_directory = str(tmp_path_factory.mktemp("terraform-plugin-cache"))
    return {"TF_PLUGIN_CACHE_DIR": cache_directory}


@pytest.fixture(scope="module")
def offline_policy(
    plugin_cache: dict[str, str], tmp_path_factory: pytest.TempPathFactory
) -> dict:
    """The S3 endpoint policy as Terraform plans it, worked out with no AWS access."""
    environment = {
        "AWS_CONFIG_FILE": os.devnull,
        "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
        "AWS_EC2_METADATA_DISABLED": "true",
    }
    environment.update(plugin_cache)
    work_directory = tmp_path_factory.mktemp("abc-5-offline-plan")
    with pytest.MonkeyPatch.context() as monkeypatch:
        for variable_name in list(os.environ):
            if variable_name.startswith("AWS_"):
                monkeypatch.delenv(variable_name)
        return evaluate_endpoint_policy_offline(work_directory, environment)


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


# --- AC2 / AC3a / AC6 ------------------------------------------------------------


def test_tc08_no_gateway_eip_vpn_or_transit_attachment_in_any_root() -> None:
    """No root declares a way out of the VPC or an hourly-billed gateway."""
    require_network_root()
    problems = []

    for root in find_terraform_roots():
        for resource in root_resources(load_root(root)):
            resource_type = resource[0]
            if resource_type in FORBIDDEN_NETWORK_RESOURCE_TYPES:
                problems.append(f"{relative_to_infra(root)}: {resource_type}")

    assert problems == []


def test_tc08_no_route_to_an_open_destination_in_any_root() -> None:
    """No aws_route or inline route sends 0.0.0.0/0 or ::/0 anywhere."""
    require_network_root()
    problems = []

    for root in find_terraform_roots():
        for resource_type, resource_name, body in root_resources(load_root(root)):
            for route in routes_of(resource_type, body):
                for argument in ROUTE_DESTINATION_ARGUMENTS:
                    if route.get(argument) in OPEN_DESTINATIONS:
                        address = f"{resource_type}.{resource_name}"
                        problems.append(f"{relative_to_infra(root)}: {address}")

    assert problems == []


# --- AC3c --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cidr, is_big_enough",
    [("10.20.0.0/24", True), ("10.20.0.0/25", False)],
    ids=["slash_24_has_251", "slash_25_has_123"],
)
def test_tc25_boundary_a_slash_24_is_enough_and_a_slash_25_is_not(
    cidr: str, is_big_enough: bool
) -> None:
    """The size rule: a /24 leaves 251 addresses (>= 200), a /25 only 123."""
    free_addresses = usable_addresses(cidr)

    assert (free_addresses >= MIN_FREE_ADDRESSES) is is_big_enough


def test_tc25_each_private_subnet_cidr_leaves_at_least_200_addresses() -> None:
    """Each private subnet's CIDR, from the variable default, is /24 or larger."""
    require_network_root()
    variables = root_named_blocks(load_root(FOUNDATION_DIR), "variable")
    assert "private_subnet_cidrs" in variables, "no private_subnet_cidrs variable"
    subnet_cidrs = variables["private_subnet_cidrs"].get("default", {})

    too_small = {}
    for zone_id, cidr in subnet_cidrs.items():
        if usable_addresses(cidr) < MIN_FREE_ADDRESSES:
            too_small[zone_id] = cidr

    assert len(subnet_cidrs) >= 2, subnet_cidrs
    assert too_small == {}


# --- AC3d --------------------------------------------------------------------------


def test_tc28_no_root_declares_a_default_vpc_or_default_subnet() -> None:
    """No root uses aws_default_vpc or aws_default_subnet (they recreate one)."""
    require_network_root()
    problems = []

    for root in find_terraform_roots():
        for resource in root_resources(load_root(root)):
            resource_type = resource[0]
            if resource_type in DEFAULT_VPC_RESOURCE_TYPES:
                problems.append(f"{relative_to_infra(root)}: {resource_type}")

    assert problems == []


def test_tc28_no_test_or_script_creates_a_default_vpc_or_subnet() -> None:
    """No Python code under infra/tests or infra/scripts creates a default VPC."""
    problems = []

    for path in python_files_to_scan():
        problems.extend(default_vpc_creations(path))

    assert problems == []


# --- AC4 ---------------------------------------------------------------------------


def test_tc31_no_subnet_maps_public_or_ipv6_addresses_on_launch() -> None:
    """No resource sets map_public_ip_on_launch or assign_ipv6_address_on_creation."""
    require_network_root()
    problems = []

    for root in find_terraform_roots():
        for resource_type, resource_name, body in root_resources(load_root(root)):
            address = f"{relative_to_infra(root)}: {resource_type}.{resource_name}"
            if body.get("map_public_ip_on_launch") is True:
                problems.append(f"{address} map_public_ip_on_launch")
            if body.get("assign_ipv6_address_on_creation") is True:
                problems.append(f"{address} assign_ipv6_address_on_creation")

    assert problems == []


# --- AC7 ---------------------------------------------------------------------------


def test_tc41_no_hard_coded_network_id_or_account_id_in_any_terraform() -> None:
    """No .tf file under infra/, fixtures included, names a network ID or account ID."""
    require_network_root()
    offending = []

    for path in terraform_files(INFRA_DIR):
        text = path.read_text()
        for match in HARD_CODED_NETWORK_ID.finditer(text):
            offending.append(f"{path.relative_to(REPO_ROOT)}: {match.group(0)}")
        for match in TWELVE_DIGIT_NUMBER.finditer(text):
            offending.append(f"{path.relative_to(REPO_ROOT)}: {match.group(0)}")

    assert offending == []


# --- AC8 ---------------------------------------------------------------------------


@pytest.mark.parametrize("resource_type", NETWORK_RESOURCE_TYPES)
def test_tc43_only_the_long_lived_foundation_root_declares_the_network(
    resource_type: str,
) -> None:
    """Exactly one root declares the VPC, subnets, route tables and endpoint."""
    require_network_root()
    roots_declaring = []

    for root in find_terraform_roots():
        for resource in root_resources(load_root(root)):
            if resource[0] == resource_type:
                roots_declaring.append(relative_to_infra(root))

    assert sorted(set(roots_declaring)) == ["foundation"]
    assert not is_test_fixture(FOUNDATION_DIR)


def test_tc43_other_roots_only_read_the_network_with_data_sources() -> None:
    """No other root manages a network resource; the lookup fixture reads it."""
    require_network_root()
    network_types = NETWORK_RESOURCE_TYPES + [
        "aws_route",
        "aws_route_table_association",
        "aws_default_route_table",
        "aws_default_security_group",
        "aws_default_network_acl",
        "aws_vpc_endpoint_route_table_association",
    ]
    problems = []

    for root in find_terraform_roots():
        if root == FOUNDATION_DIR:
            continue
        for resource in root_resources(load_root(root)):
            resource_type = resource[0]
            if resource_type in network_types:
                problems.append(f"{relative_to_infra(root)}: {resource_type}")
    lookup_data_sources = every_data_source(load_root(NETWORK_LOOKUP_DIR))

    assert problems == []
    assert ("aws_vpc", "core_banking") in lookup_data_sources
    assert ("aws_subnets", "private") in lookup_data_sources


# --- AC8b --------------------------------------------------------------------------


def test_tc50_kms_tf_is_unchanged_from_main() -> None:
    """`git diff main -- infra/foundation/kms.tf` is empty."""
    result = run_command(
        ["git", "diff", "--exit-code", "main", "--", "infra/foundation/kms.tf"],
        REPO_ROOT,
    )

    assert result.returncode == 0, describe_result(result)


def test_tc50_abc_4_offline_tests_were_only_added_to() -> None:
    """ABC-4's offline tests on main are all still there, unchanged or extended."""
    path = INFRA_TESTS_DIR / ABC_4_OFFLINE_TESTS
    main_source = main_branch_text(path)
    assert main_source is not None, f"{path} is not on main"

    problems = changes_that_are_not_additions(main_source, path.read_text(), [])

    assert problems == []


def test_tc50_abc_4_offline_tests_pass(make_test_output: dict[str, object]) -> None:
    """Every ABC-4 offline test passes in `make test` (nested-run guards skip)."""
    outcomes = outcomes_in_file(make_test_output["output"], ABC_4_OFFLINE_TESTS)

    not_passed = []
    for test_name, outcome in outcomes.items():
        if outcome != "PASSED":
            not_passed.append(f"{test_name}: {outcome}")
    expected_skips = []
    for test_name in ABC_4_MAKE_TEST_READERS:
        expected_skips.append(f"{test_name}: SKIPPED")
    assert sorted(not_passed) == sorted(expected_skips)


# --- AC9 ---------------------------------------------------------------------------


def test_tc52_terraform_fmt_check_passes_for_every_root() -> None:
    """`terraform fmt -check -recursive` reports no changes anywhere in infra/."""
    require_network_root()

    result = run_terraform(["fmt", "-check", "-recursive"], INFRA_DIR)

    assert result.returncode == 0, describe_result(result)


def test_tc52_init_without_backend_and_validate_pass_in_every_root(
    plugin_cache: dict[str, str], tmp_path: Path
) -> None:
    """`init -backend=false` and `validate` exit 0 in every root, network_lookup too."""
    require_network_root()
    roots = find_terraform_roots()
    assert NETWORK_LOOKUP_DIR in roots

    for root in roots:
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


def test_tc52_make_test_passes_without_credentials_and_validates_the_roots(
    make_test_output: dict[str, object],
) -> None:
    """`make test` exits 0 with no credentials and validates foundation and lookup."""
    output = make_test_output["output"]

    assert make_test_output["exit_code"] == 0, output
    assert "terraform validate: infra/foundation\n" in output
    assert "terraform validate: infra/tests/fixtures/network_lookup\n" in output


def test_tc52_every_abc_5_aws_test_is_skipped_in_make_test(
    make_test_output: dict[str, object],
) -> None:
    """`make test` skips every ABC-5 real-AWS test when the run has not opted in."""
    outcomes = outcomes_in_file(make_test_output["output"], ABC_5_AWS_TESTS)

    assert set(outcomes.values()) == {"SKIPPED"}


def test_tc52_make_lint_passes() -> None:
    """`make lint` exits 0 with the network and its tests present."""
    require_network_root()

    result = run_command(["make", "lint"], REPO_ROOT)

    assert result.returncode == 0, describe_result(result)


# --- ABC-3 regression --------------------------------------------------------------


def test_tc53_abc_3_offline_tests_pass_with_the_network_present(
    make_test_output: dict[str, object],
) -> None:
    """Every ABC-3 offline test passes in `make test` with the new root and fixture."""
    require_network_root()

    outcomes = outcomes_in_file(make_test_output["output"], ABC_3_OFFLINE_TESTS)

    not_passed = []
    for test_name, outcome in outcomes.items():
        if outcome != "PASSED":
            not_passed.append(f"{test_name}: {outcome}")
    # The only skip is the guard that stops `make test` starting itself again.
    assert not_passed == ["test_tc43_make_test_passes: SKIPPED"]
    assert REPLACEMENT_ABC_3_TEST in outcomes


def test_tc53_abc_3_offline_tests_changed_only_by_the_tc28_replacement() -> None:
    """ABC-3's tests on main are unchanged except design D3's TC28 replacement."""
    path = INFRA_TESTS_DIR / ABC_3_OFFLINE_TESTS
    main_source = main_branch_text(path)
    assert main_source is not None, f"{path} is not on main"
    current_source = path.read_text()

    problems = changes_that_are_not_additions(
        main_source, current_source, [REPLACED_ABC_3_TEST]
    )

    assert problems == []
    assert f"def {REPLACEMENT_ABC_3_TEST}(" in current_source
    assert f"def {REPLACED_ABC_3_TEST}(" not in current_source


def test_tc53_shared_test_helpers_were_only_added_to() -> None:
    """infra_support.py, aws_support.py, kms_support.py and conftest.py only grew."""
    problems = []

    for file_name in [
        "infra_support.py",
        "aws_support.py",
        "kms_support.py",
        "conftest.py",
    ]:
        path = INFRA_TESTS_DIR / file_name
        main_source = main_branch_text(path)
        assert main_source is not None, f"{path} is not on main"
        for problem in changes_that_are_not_additions(
            main_source, path.read_text(), []
        ):
            problems.append(f"{file_name}: {problem}")

    assert problems == []


# --- Extra checks from the design: 3.1 resources -------------------------------------


def test_design_3_1_variable_defaults() -> None:
    """vpc_name, vpc_cidr and private_subnet_cidrs have the contract's defaults."""
    require_network_root()
    variables = root_named_blocks(load_root(FOUNDATION_DIR), "variable")

    assert variables["vpc_name"].get("default") == VPC_NAME
    assert variables["vpc_cidr"].get("default") == VPC_CIDR
    assert variables["private_subnet_cidrs"].get("default") == PRIVATE_SUBNET_CIDRS


def test_design_3_1_private_subnets_are_two_zones_inside_the_vpc_range() -> None:
    """The subnet map's defaults are two AZ IDs with separate ranges inside vpc_cidr."""
    require_network_root()
    variables = root_named_blocks(load_root(FOUNDATION_DIR), "variable")
    vpc_range = ipaddress.ip_network(variables["vpc_cidr"].get("default"))
    subnet_cidrs = variables["private_subnet_cidrs"].get("default")

    subnet_ranges = []
    for cidr in subnet_cidrs.values():
        subnet_ranges.append(ipaddress.ip_network(cidr))

    assert len(subnet_cidrs) == 2
    for subnet_range in subnet_ranges:
        assert subnet_range.subnet_of(vpc_range), subnet_range
    assert not subnet_ranges[0].overlaps(subnet_ranges[1])


def test_design_3_1_vpc_settings() -> None:
    """The VPC uses var.vpc_cidr, has DNS support and host names, and no IPv6."""
    vpc = raw_foundation_resource("aws_vpc", "main")

    assert vpc.get("cidr_block") == "${var.vpc_cidr}"
    assert vpc.get("enable_dns_support") is True
    assert vpc.get("enable_dns_hostnames") is True
    assert vpc.get("assign_generated_ipv6_cidr_block") in [None, False]
    assert "ipv6_cidr_block" not in vpc
    assert "ipv6_ipam_pool_id" not in vpc
    assert vpc.get("tags") == {"Name": "${var.vpc_name}"}


def test_design_3_1_private_subnet_settings() -> None:
    """One subnet per AZ ID in the map, no public or IPv6 addresses, Name and tier."""
    subnet = raw_foundation_resource("aws_subnet", "private")

    assert subnet.get("for_each") == "${var.private_subnet_cidrs}"
    assert subnet.get("availability_zone_id") == "${each.key}"
    assert subnet.get("cidr_block") == "${each.value}"
    assert subnet.get("map_public_ip_on_launch") is False
    assert subnet.get("assign_ipv6_address_on_creation") is False
    assert subnet.get("tags") == {
        "Name": "${var.vpc_name}-private-${each.key}",
        "tier": "private",
    }


def test_design_3_1_private_route_table_has_no_routes_and_every_subnet_uses_it() -> (
    None
):
    """The private route table declares no route; each subnet is associated with it."""
    route_table = raw_foundation_resource("aws_route_table", "private")
    association = raw_foundation_resource("aws_route_table_association", "private")

    assert "route" not in route_table
    assert route_table.get("tags") == {"Name": "${var.vpc_name}-private"}
    assert "aws_subnet.private" in str(association.get("for_each"))
    assert "aws_route_table.private.id" in str(association.get("route_table_id"))


def test_design_3_1_main_route_table_is_adopted_with_no_routes() -> None:
    """aws_default_route_table.main sets route = [] and its unused Name."""
    main_table = raw_foundation_resource("aws_default_route_table", "main")

    assert main_table.get("route") == []
    assert "aws_vpc.main.default_route_table_id" in str(
        main_table.get("default_route_table_id")
    )
    assert main_table.get("tags") == {"Name": "${var.vpc_name}-main-unused"}


def test_design_3_1_default_security_group_is_adopted_with_no_rules() -> None:
    """aws_default_security_group.default has no ingress and no egress blocks."""
    group = raw_foundation_resource("aws_default_security_group", "default")

    assert "ingress" not in group
    assert "egress" not in group
    assert "aws_vpc.main.id" in str(group.get("vpc_id"))
    assert group.get("tags") == {"Name": "${var.vpc_name}-default-no-rules"}


def test_design_3_1_default_network_acl_restates_the_aws_default_rules() -> None:
    """The default NACL keeps AWS's allow-all rule 100 both ways, on the subnets."""
    network_acl = raw_foundation_resource("aws_default_network_acl", "default")

    for direction in ["ingress", "egress"]:
        rules = single_block(network_acl, direction)
        assert len(rules) == 1, f"{direction}: {rules}"
        rule = rules[0]
        assert rule.get("rule_no") == 100
        assert rule.get("action") == "allow"
        assert rule.get("cidr_block") == "0.0.0.0/0"
        assert str(rule.get("protocol")) == "-1"
        assert rule.get("from_port") == 0
        assert rule.get("to_port") == 0
    assert "aws_subnet.private" in str(network_acl.get("subnet_ids"))
    assert network_acl.get("tags") == {"Name": "${var.vpc_name}-default"}


def test_design_3_1_s3_endpoint_is_a_gateway_on_the_private_route_table() -> None:
    """The endpoint is a Gateway for S3 in us-east-1 on the private route table."""
    endpoint = raw_foundation_resource("aws_vpc_endpoint", "s3")

    service_name = str(endpoint.get("service_name"))
    service_name = service_name.replace("${local.region}", "us-east-1")
    assert service_name == "com.amazonaws.us-east-1.s3"
    assert endpoint.get("vpc_endpoint_type") == "Gateway"
    assert endpoint.get("route_table_ids") == ["${aws_route_table.private.id}"]
    assert "policy" in endpoint
    assert endpoint.get("tags") == {"Name": "${var.vpc_name}-s3"}


def test_design_3_1_check_block_warns_if_a_default_vpc_comes_back() -> None:
    """A top-level data "aws_vpcs" "default" feeds check "no_default_vpc".

    The lookup (is-default = true) is a top-level data source, and the check
    block holds only one assert on its IDs. A data source nested inside a check
    block is always deferred to apply, so every plan with no changes would show
    a pending read and `terraform plan -detailed-exitcode` would exit 2.
    """
    require_network_root()
    foundation = load_root(FOUNDATION_DIR)
    data_bodies = {}
    for block in foundation.get("data", []):
        for data_type, named_bodies in block.items():
            for data_name, body in named_bodies.items():
                data_bodies[f"{data_type}.{data_name}"] = body
    checks = root_named_blocks(foundation, "check")
    assert "aws_vpcs.default" in data_bodies, sorted(data_bodies)
    assert "no_default_vpc" in checks, sorted(checks)
    check_body = checks["no_default_vpc"]

    filters = data_bodies["aws_vpcs.default"].get("filter", [])
    conditions = []
    for assert_block in check_body.get("assert", []):
        conditions.append(str(assert_block.get("condition")))

    assert {"name": "is-default", "values": ["true"]} in filters
    assert check_body.get("data", []) == []
    assert len(conditions) == 1
    assert "data.aws_vpcs.default.ids" in conditions[0]
    assert "length(" in conditions[0]
    assert "== 0" in conditions[0]


def test_design_3_1_outputs_exist() -> None:
    """The root outputs vpc_id, private_subnet_ids and s3_endpoint_id."""
    require_network_root()
    outputs = root_named_blocks(load_root(FOUNDATION_DIR), "output")

    for output_name in ["vpc_id", "private_subnet_ids", "s3_endpoint_id"]:
        assert output_name in outputs, output_name


def test_design_3_1_no_network_resource_has_prevent_destroy() -> None:
    """Network resources have no prevent_destroy (only the key and alias do)."""
    require_network_root()
    problems = []

    for resource_type, resource_name, body in root_resources(load_root(FOUNDATION_DIR)):
        if resource_type.startswith("aws_kms_"):
            continue
        for lifecycle in body.get("lifecycle", []):
            if lifecycle.get("prevent_destroy") is True:
                problems.append(f"{resource_type}.{resource_name}")

    assert problems == []


def test_design_3_1_no_resource_sets_a_cost_tag_itself() -> None:
    """Network resources take the cost tags only from default_tags (design D3)."""
    require_network_root()
    problems = []

    for resource_type, resource_name, body in root_resources(load_root(FOUNDATION_DIR)):
        tags = body.get("tags", {})
        if not isinstance(tags, dict):
            problems.append(f"{resource_type}.{resource_name} tags {tags!r}")
            continue
        for tag_key in tags:
            if tag_key in COST_TAGS:
                problems.append(f"{resource_type}.{resource_name} sets {tag_key}")

    assert problems == []


# --- Extra checks from the design: 3.2 endpoint policy --------------------------------


def test_design_3_2_endpoint_policy_is_exactly_the_two_design_statements(
    offline_policy: dict,
) -> None:
    """The planned policy holds design 3.2's two statements and nothing else."""
    problems = design_policy_problems(offline_policy, OFFLINE_ORGANIZATION_ID)

    assert problems == [], offline_policy


def test_design_3_2_endpoint_policy_follows_the_tc12_rules(
    offline_policy: dict,
) -> None:
    """Offline TC12: each Allow is the org statement or names AWS-owned buckets."""
    problems = endpoint_policy_problems(offline_policy, OFFLINE_ORGANIZATION_ID)

    assert problems == [], offline_policy


def test_design_3_2_aws_owned_buckets_are_exactly_the_three_design_buckets(
    offline_policy: dict,
) -> None:
    """Offline TC13/TC14: the AWS-owned buckets are the three, all us-east-1, no AL2."""
    bucket_names = aws_owned_bucket_names(offline_policy, OFFLINE_ORGANIZATION_ID)

    assert bucket_names == AWS_OWNED_BUCKETS
    assert aws_owned_bucket_problems(bucket_names) == []


def test_design_3_2_organization_id_comes_from_the_organizations_data_source() -> None:
    """The root reads the organization ID with aws_organizations_organization (D4)."""
    require_network_root()
    data_sources = every_data_source(load_root(FOUNDATION_DIR))
    data_types = []
    for data_source in data_sources:
        data_types.append(data_source[0])

    network_text = NETWORK_FILE.read_text()

    assert "aws_organizations_organization" in data_types
    assert "aws:PrincipalOrgID" not in network_text
    assert "${aws:" not in network_text


def test_design_3_2_aws_owned_bucket_names_are_not_a_variable() -> None:
    """No variable default holds an AWS-owned bucket, so input can't widen the list."""
    require_network_root()
    variables = root_named_blocks(load_root(FOUNDATION_DIR), "variable")

    problems = []
    for variable_name, body in variables.items():
        default_text = str(body.get("default"))
        for bucket in AWS_OWNED_BUCKETS:
            bucket_stem = bucket.replace("us-east-1", "")
            if bucket_stem.strip("-") in default_text:
                problems.append(f"{variable_name} holds {bucket}")

    assert problems == []


def test_design_3_2_network_tf_cites_the_source_of_each_aws_owned_bucket() -> None:
    """network.tf cites the AWS documentation page of each AWS-owned bucket."""
    require_network_root()
    network_text = NETWORK_FILE.read_text()

    missing = []
    for bucket, source_url in AWS_OWNED_BUCKET_SOURCES.items():
        if source_url not in network_text:
            missing.append(f"{bucket}: {source_url}")

    assert missing == []


# --- Extra checks from the design: 3.3 lookup fixture ---------------------------------


def test_design_3_3_lookup_fixture_finds_the_vpc_by_name_and_subnets_by_tier() -> None:
    """network_lookup finds the VPC by Name tag and the subnets by vpc-id and tier."""
    lookup = load_root(NETWORK_LOOKUP_DIR)
    data_bodies = {}
    for block in lookup.get("data", []):
        for data_type, named_bodies in block.items():
            for data_name, body in named_bodies.items():
                data_bodies[f"{data_type}.{data_name}"] = body
    variables = root_named_blocks(lookup, "variable")

    vpc = data_bodies["aws_vpc.core_banking"]
    subnets = data_bodies["aws_subnets.private"]
    assert vpc.get("tags") == {"Name": "${var.vpc_name}"}
    assert variables["vpc_name"].get("default") == VPC_NAME
    assert subnets.get("filter") == [
        {"name": "vpc-id", "values": ["${data.aws_vpc.core_banking.id}"]}
    ]
    assert subnets.get("tags") == {"tier": "${var.private_subnet_tier}"}
    assert variables["private_subnet_tier"].get("default") == "private"


def test_design_3_3_lookup_fixture_creates_nothing_in_aws() -> None:
    """network_lookup manages only terraform_data.network and outputs the IDs."""
    lookup = load_root(NETWORK_LOOKUP_DIR)

    resources = []
    for resource in root_resources(lookup):
        resources.append(f"{resource[0]}.{resource[1]}")
    outputs = root_named_blocks(lookup, "output")

    assert resources == ["terraform_data.network"]
    assert sorted(outputs) == ["private_subnet_ids", "vpc_id"]


# --- Extra checks from the design: 3.5 key and alias unchanged ------------------


def test_design_3_5_no_moved_removed_or_import_block_in_foundation() -> None:
    """The foundation root has no moved, removed or import block."""
    require_network_root()
    foundation = load_root(FOUNDATION_DIR)

    for block_kind in ["moved", "removed", "import"]:
        assert foundation.get(block_kind, []) == [], block_kind


def test_design_3_5_no_new_foundation_reference_to_the_kms_resources() -> None:
    """Outside kms.tf, foundation mentions aws_kms_* only where it did on main."""
    require_network_root()
    problems = []

    for path in sorted(FOUNDATION_DIR.glob("*.tf")):
        if path.name == "kms.tf":
            continue
        main_text = main_branch_text(path) or ""
        main_lines = []
        for line in main_text.splitlines():
            if "aws_kms_" in line:
                main_lines.append(line.strip())
        for line in path.read_text().splitlines():
            if "aws_kms_" in line and line.strip() not in main_lines:
                problems.append(f"{path.name}: {line.strip()}")

    assert problems == []


def test_design_3_5_kms_variables_keep_their_defaults() -> None:
    """kms_key_alias, kms_log_group_prefixes and cost_tags keep ABC-4's defaults."""
    variables = root_named_blocks(load_root(FOUNDATION_DIR), "variable")

    assert variables["kms_key_alias"].get("default") == KEY_ALIAS_NAME
    assert variables["kms_log_group_prefixes"].get("default") == LOG_GROUP_PREFIXES
    assert variables["cost_tags"].get("default") == COST_TAGS


@pytest.mark.parametrize("file_name", UNCHANGED_FOUNDATION_FILES)
def test_design_3_5_foundation_file_is_unchanged_from_main(file_name: str) -> None:
    """kms.tf, main.tf, providers.tf, versions.tf, backend.tf and the lock file stay."""
    relative_path = f"infra/foundation/{file_name}"

    result = run_command(
        ["git", "diff", "--exit-code", "main", "--", relative_path], REPO_ROOT
    )

    assert result.returncode == 0, describe_result(result)


# --- Extra checks from the design: 3.6 build files -----------------------------


def test_design_3_6_make_test_picks_up_network_lookup_but_not_scripts() -> None:
    """The Makefile's roots include the lookup fixture; infra/scripts/ is not a root."""
    result = run_command(["make", "-n", "test"], REPO_ROOT)

    assert result.returncode == 0, describe_result(result)
    assert "infra/tests/fixtures/network_lookup" in result.stdout
    assert "infra/scripts" not in result.stdout
