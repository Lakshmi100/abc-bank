# Review: ABC-3 Terraform state storage for the ABC Bank account

**Verdict:** APPROVE

Loop 1. The loop-0 must-fix (`make test` reached AWS and failed in a working
copy where `infra/bootstrap/` had been initialised against the S3 backend) is
resolved by commit 9e8b8c1. That commit changes only the `Makefile` `test`
target and one README command. No test files changed. No must-fix items remain.

Reviewed in loop 1: `git show 9e8b8c1`, `git diff main...HEAD`, the loop-0
review (`review.loop0.md`), and the rules on the new commit. The loop-0 evidence
still stands, and this loop did not repeat it: the first-run log, `make test-aws`
(35 passed), the read-only checks of the live bucket policy and tags, and
0 versions under `tests/`. No AWS calls were made in loop 1.

## Loop 1: fix verification

- **Change:** for each root, `make test` now creates `data_dir=$(mktemp -d)`
  and runs `init -backend=false -input=false -lockfile=readonly` and `validate`
  with `TF_DATA_DIR=$data_dir`. It then removes the directory, with an `EXIT`
  trap so the directory is also cleaned up on failure under `set -e`. A root's
  own `.terraform/` is no longer read. This is the same approach TC42 and
  `conftest.py` already use.
- **Reproduced in `/Users/yuvaraj/abc-bank`.** `infra/bootstrap/.terraform/terraform.tfstate`
  still holds the saved `s3` backend for `abc-bank-offers-platform`. I ran
  `env -u AWS_PROFILE AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null make test`
  with the scratchpad venv first on PATH. Result: `terraform validate:
  infra/bootstrap`, then Success; `infra/tests/fixtures/state_probe`, then Success;
  pytest 35 passed, 37 skipped; exit 0. The S3 403 error from loop 0 is gone.
  Since no credentials were available, an AWS call would have failed, so the
  target is offline.
- **No side effects.** The md5 of `infra/bootstrap/.terraform/terraform.tfstate`
  and of `.terraform.lock.hcl` was the same before and after the run, and
  `git status` showed no new changes. Running with `TMPDIR` set to a dedicated
  directory left no Terraform data directories behind.
- **`make lint`:** ruff check passed, ruff format check passed (24 files), and
  `terraform fmt -check -recursive` passed. Exit 0.
- **README:** section 2 now runs `terraform init -lockfile=readonly` for the
  first bootstrap init. This applies the loop-0 suggestion, and it is
  consistent with the committed lock file (3 platforms) and the Makefile.

## Design conformance

| Design item | Implemented | Notes |
|---|---|---|
| 3.1 root layout (`versions`, `providers`, `variables`, `main`, `outputs`, `backend`, lock file) | Yes | `>= 1.10, < 2.0`, `aws ~> 6.0`, region `us-east-1`, no `profile`, `default_tags { tags = var.cost_tags }`, every variable has `description` and `type`, every output has `description`. No 12-digit literals; account and partition come from data sources |
| 3.1 lock file platforms | Yes, plus one | Lock file has 3 `h1:` hashes; README's command adds `-platform=darwin_amd64` to the design's `darwin_arm64` and `linux_amd64`. Justified (the local Terraform binary is `darwin_amd64`); see Suggestions |
| 3.2 backend block | Yes | bucket, key `bootstrap/terraform.tfstate`, region, `use_lockfile = true`, `encrypt = true`; no forbidden arguments |
| 3.2 fixture partial backend (no key) | Yes | `infra/tests/fixtures/state_probe/backend.tf` |
| 3.3 variables (5, names, types, defaults) | Yes | Exact |
| 3.3 `aws_s3_bucket.state` (`force_destroy = false`, `prevent_destroy = true`) | Yes | |
| 3.3 versioning `Enabled`, no lifecycle rule | Yes | |
| 3.3 SSE `AES256` | Yes | Q3 decision |
| 3.3 public-access block, all four `true` | Yes | |
| 3.3 ownership `BucketOwnerEnforced` | Yes | |
| 3.3 bucket policy: `DenyInsecureTransport`, `DenyAllButStatePrincipals` (`ArnNotLike aws:PrincipalArn`, 3 patterns), no Allow, `depends_on` PAB | Yes | Confirmed against the live policy |
| 3.3 outputs `state_bucket_name`, `state_bucket_arn` | Yes | |
| 3.4 fixture (`revision`, `hold_seconds`, `terraform_data` + `local-exec sleep`, no AWS provider) | Yes | Follows the design, not `time_sleep`, as design-feedback requires |
| 3.5 README sections 1 to 7 | Yes | Prerequisites with account check, bootstrap steps (name check 404/403, local apply, migrate, delete local state, `state list`), backend block and key rule, state rules (Q4: no secrets), restore as admin, recovery, cost |
| 3.6 Makefile `test`, `lint`, `test-aws` | Yes | Loop-0 defect fixed in 9e8b8c1: `test` now inits and validates each root in a throwaway `TF_DATA_DIR`. `-lockfile=readonly` on init is a sensible addition |
| 3.6 `requirements-dev.txt` (`~=` pins: pytest, ruff, boto3, python-hcl2) | Yes | |
| 3.6 `pyproject.toml` (testpaths, `aws` marker, `py311`, `select = E,F,I,B`) | Yes, plus one | `extend-exclude = [".claude"]` is not in the design; judged below |
| 3.7 cost under $0.10/month | Yes | README section 7 |

**Known deviation: ruff `extend-exclude = [".claude"]`.** Not in the design.
I checked that it is needed: `ruff format --check --isolated .` fails on a
Python block inside a Markdown file under `.claude/` (the factory's style
guide). RULES.md forbids editing `.claude/` unless the story asks, so ruff has
to exclude it or `make lint` can never pass. The exclusion is narrow, touches
only factory-owned files, and is explained in a comment and in the commit
message. The RULES.md "lint configuration" boundary does not apply, because
this story creates the lint configuration. **Accepted.** The PR should list it
as a deviation from the design.

## Traceability

Offline tests were run by the reviewer in loop 0 in a fresh clone, and again in
loop 1 in `/Users/yuvaraj/abc-bank` itself (S3-initialised `infra/bootstrap/.terraform/`,
no AWS credentials): `make test` 35 passed, 37 skipped, exit 0; `make lint` pass. Real-AWS tests come
from the orchestrator's `make test-aws` run (35 passed, 0 failed, 0 skipped).

| Test-plan case | Test function | Passing |
|----------------|---------------|---------|
| TC01 | `test_manual_checks.py::test_tc01_first_run_log_from_empty_account_is_in_the_pr` (manual, skipped); `test_state_bucket_aws.py::test_tc01_bucket_exists_in_us_east_1_owned_by_abc_bank_account` | Manual: first-run log shows 404 name check, 6 added, migrate, `state list`, plan no changes. AWS test passed |
| TC02 | `test_tc02_readme_exists_and_names_bootstrap_root`, `..._gives_commands_to_create_the_bucket`, `..._gives_step_moving_bootstrap_state_into_bucket`, `..._gives_backend_settings_for_other_roots`, `..._has_restore_recovery_state_rules_and_cost_sections` | Yes (offline) |
| TC03 | `test_tc03_bootstrap_rerun_plan_shows_no_changes` | Yes (AWS) |
| TC04 | `test_tc04_bootstrap_provider_and_backend_region_is_us_east_1`, `test_tc04_no_account_id_literal_in_any_terraform_file` | Yes (offline) |
| TC05 | `test_tc05_probe_root_init_and_apply_store_state_in_bucket` (AWS), `test_tc05_probe_fixture_has_no_aws_provider_or_aws_resources` (offline) | Yes |
| TC06 | `test_tc06_probe_apply_leaves_bootstrap_state_unchanged` | Yes (AWS) |
| TC07 | `test_tc07_init_with_wrong_region_fails_and_creates_no_state` | Yes (AWS) |
| TC08 | `test_tc08_bootstrap_state_list_works_from_a_fresh_clone` | Yes (AWS) |
| TC09 | `test_tc09_no_state_terraform_dirs_or_tfvars_are_tracked`, `test_tc09_gitignore_excludes_state_and_terraform_dirs` | Yes (offline) |
| TC10 | `test_tc10_bootstrap_uses_s3_backend_with_documented_bucket_region_and_key`, `test_tc10_readme_names_the_same_bucket_as_bootstrap_backend`, `test_tc10_bootstrap_bucket_name_variable_defaults_to_state_bucket` | Yes (offline) |
| TC11 | `test_tc11_every_root_uses_s3_backend_with_bucket_region_lockfile_and_encrypt`, `test_tc11_no_root_uses_a_forbidden_backend_argument`, `test_tc11_every_root_key_follows_its_path_and_fixtures_have_no_key`, `test_tc11_no_two_roots_share_or_nest_a_state_key`, `test_tc11_every_root_pins_terraform_and_aws_provider_versions` | Yes (offline) |
| TC12 | `test_tc12_second_apply_during_running_apply_fails_with_lock_error` | Yes (AWS) |
| TC13 | `test_tc13_plan_and_destroy_during_running_apply_fail_with_lock_error` | Yes (AWS) |
| TC14 | `test_tc14_lock_is_released_after_apply_and_no_stale_lock_remains` | Yes (AWS) |
| TC15 | `test_tc15_two_state_changing_applies_keep_two_readable_versions` | Yes (AWS) |
| TC16 | `test_tc16_restoring_an_earlier_version_brings_back_the_earlier_state` | Yes (AWS) |
| TC17 | `test_tc17_bucket_versioning_is_enabled` | Yes (AWS) |
| TC18 | `test_tc18_no_lifecycle_rule_expires_noncurrent_versions` | Yes (AWS) |
| TC19 | `test_tc19_all_four_public_access_blocks_are_on` | Yes (AWS) |
| TC20 | `test_tc20_bucket_policy_denies_all_s3_actions_without_tls` | Yes (AWS) |
| TC21 | `test_tc21_simulator_denies_admin_state_access_without_tls` | Yes (AWS) |
| TC22 | `test_tc22_unsigned_requests_are_refused_and_bucket_is_not_public` | Yes (AWS) |
| TC23 | `test_tc23_plain_http_request_by_allowed_role_is_refused` | Yes (AWS) |
| TC24 | `test_tc24_bucket_default_encryption_is_sse_s3_aes256` | Yes (AWS) |
| TC25 | `test_tc25_state_objects_are_encrypted_with_aes256` | Yes (AWS) |
| TC26 | `test_tc26_bucket_has_exactly_the_four_cost_tags` | Yes (AWS; also confirmed live by the reviewer) |
| TC27 | `test_tc27_every_taggable_bootstrap_resource_has_the_cost_tags` | Yes (AWS) |
| TC28 | `test_tc28_cost_tags_default_has_the_four_exact_values`, `test_tc28_every_aws_provider_applies_cost_tags_as_default_tags`, `test_tc28_no_resource_sets_its_own_tags` | Yes (offline) |
| TC29 | `test_tc29_tc30_sso_roles_are_allowed_state_get_and_put[Administrator]` | Yes (AWS) |
| TC30 | `test_tc29_tc30_sso_roles_are_allowed_state_get_and_put[ABCBankEngineering]` | Yes (AWS) |
| TC31 | `test_tc31_recovery_role_is_allowed_state_get_and_put` | Yes (AWS) |
| TC32 | `test_tc32_every_other_role_including_service_linked_is_denied` | Yes (AWS). Includes service-linked roles, per design-feedback |
| TC33 | `test_tc33_probe_roles_granted_state_access_are_explicitly_denied` (both probes: `/eng/` with boundary, `/` without) | Yes (AWS) |
| TC34 | `test_tc34_bucket_policy_has_no_open_allow_and_no_foreign_principal` | Yes (AWS) |
| TC35 | `test_tc35_sso_roles_are_allowed_to_list_the_bucket` | Yes (AWS) |
| TC36 | `test_tc36_destroying_probe_root_leaves_bucket_and_other_state_in_place` | Yes (AWS) |
| TC37 | `test_tc37_bootstrap_state_lists_same_resources_after_probe_destroy` | Yes (AWS) |
| TC38 | `test_tc38_bootstrap_bucket_cannot_be_destroyed_by_terraform`, `test_tc38_no_other_root_declares_the_state_bucket` | Yes (offline) |
| TC39 | `test_manual_checks.py::test_tc39_pr_states_monthly_cost_under_fifty_cents` (manual, skipped) | Pending: the PR does not exist yet. README states "under $0.10" |
| TC40 | `test_tc40_total_stored_bytes_are_far_below_the_cost_ceiling` | Yes (AWS) |
| TC41 | `test_tc41_terraform_fmt_check_passes[bootstrap, fixtures]` | Yes (offline) |
| TC42 | `test_tc42_terraform_init_without_backend_and_validate_pass[bootstrap, state_probe]`, `test_tc42_bootstrap_commits_provider_lock_file` | Yes (offline) |
| TC43 | `test_tc43_every_variable_and_output_has_a_description`, `test_tc43_makefile_defines_target[test, lint]`, `test_tc43_make_lint_passes`, `test_tc43_make_test_passes` | Yes, in a fresh clone and in the initialised main working copy (loop 1) |
| TC44 | `test_tc44_probe_teardown_removes_only_its_own_state_and_lock` | Yes (AWS). Reviewer confirmed 0 versions or markers under `tests/` |
| TC45 | `test_tc45_no_iam_users_access_keys_or_public_bucket_settings`, `test_tc45_bootstrap_has_public_access_block_for_the_bucket` | Yes (offline) |

Acceptance criteria: every AC from AC1 to AC9 has at least one passing test.
AC1 is backed by the first-run log plus TC03, as design-feedback decided.
AC8a (TC39) is a check of the PR text, still to be done when the PR is written.

## Test integrity

`git diff 89d4f0f HEAD -- infra/tests` is empty. Neither the implementer's
commit e22c8e5 nor the fix commit 9e8b8c1 changed, deleted or skipped any test.
9e8b8c1 touches only `Makefile` (+10/-2) and `infra/README.md` (+1/-1). The only
skipped tests are still the tester's manual cases (TC01, TC39) and the
`aws`-marked tests.

## Rules (branch, trailers, scope, dependencies)

- **Branch:** `ABC-3-terraform-state` matches `<KEY>-short-description`.
- **Trailers:** all four commits (cb4dc92, 89d4f0f, e22c8e5, 9e8b8c1) parse
  `Story: ABC-3`, `Agent: claude-code/<role>` and `Co-Authored-By` in one
  trailer block. 9e8b8c1 is `Agent: claude-code/implementer`, and its message
  explains the review fix.
- **Scope:** the fix stays inside the files the design names (`Makefile`,
  `infra/README.md`). The branch as a whole still changes only `infra/`,
  `docs/stories/ABC-3/` and the root build files (`Makefile`, `pyproject.toml`,
  `requirements-dev.txt`). Nothing under `.claude/`, `.github/` or `AGENTS.md`
  changed.
- **Dependencies:** the fix adds none. The four dev dependencies (pytest, ruff,
  boto3, python-hcl2) are the same as in loop 0. The design lists them, and the
  PR must list them too.
- **AGENTS.md boundaries:** same as loop 0. No state, `.terraform/` or
  `.tfvars` is tracked; no IAM users or keys; no NAT; region `us-east-1`; no
  hard-coded account IDs; tags come from `default_tags`. The resources are
  long-lived with no hourly billing, so B5 does not apply.
- **DoD additions (long-lived root):** `terraform validate` and `fmt -check`
  pass. The PR must state the monthly cost (under $0.10) and include the
  first-run log. `terraform plan` showed no changes after apply (first-run log,
  TC03).

## Must fix

None. Loop-0 item 1 (`make test` not offline in an initialised working copy)
is resolved and verified above.

## Suggestions

- PR text: list the ruff `.claude` exclusion and the extra `darwin_amd64` lock
  file platform as design deviations. List the four new dev dependencies.
  State "Expected monthly cost: under $0.10" (AC8a, TC39). Include the
  first-run log (AC1, TC01). Mention the loop-1 Makefile fix.
- First-run log: consider redacting the account ID and SSO session name in the
  public PR. The empty `exit=` lines are cosmetic.
- Makefile: `mktemp -d` puts a full provider download in `$TMPDIR` for each
  root on every `make test`. That is fine at two roots. If the root count
  grows, consider a shared `TF_PLUGIN_CACHE_DIR` to avoid repeat downloads.
  This is optional.
