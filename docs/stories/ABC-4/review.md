# Review: ABC-4 Customer-managed KMS key for ABC Bank data

**Verdict:** APPROVE

No must-fix items. Reviewed `git diff main...HEAD` (4 commits) against the
story, the design, the test plan and the owner's decisions in
`design-feedback.md`, which override the others.

What I ran myself:

- **`make test`, no AWS credentials:** 54 passed, 84 skipped, in a checkout
  where `infra/foundation/` is set up against the S3 backend (the situation
  that broke it in ABC-3). All four roots validate.
- **`make lint`, no AWS credentials:** clean.
- **Read-only AWS calls as admin:** the live key, its policy, rotation, tags and
  grants, and a search for leftovers.
- **TC38:** a plan in a temp copy with local state, never applied.

I did not run `make test-aws`. For those tests I read the logs of the two
owner-approved runs: run 1 had 78 passed and 1 failed (AC4's simulator check),
and run 2, after the approved correction, had 79 passed.

## Design conformance

| Design item | Implemented | Notes |
|---|---|---|
| 3.1 root files, backend key, version pins, `cost_tags` | Yes | Same as `infra/bootstrap/` apart from comments and the state key. The lock file is identical and covers three platforms |
| 3.1 variables and outputs | Yes | Names, types and defaults match |
| 3.1 `aws_kms_key.core_banking` | Yes | Every setting matches, including the 30-day window and `prevent_destroy` |
| 3.1 `aws_kms_alias.core_banking` | Yes | `alias/abc-bank-kms-key`, `prevent_destroy` |
| 3.2 key policy, exactly two statements | Yes | The live policy matches, and names no IAM role |
| 3.4 lookup with `data "aws_kms_key"` | Yes | `key_lookup` fixture and `infra/README.md` section 8 |
| 3.5 access checks | Yes | AC4's second simulator run is replaced (design-feedback Round 2) |
| 3.6 existing tests cover the new roots | Yes | |
| 3.7 cost | Yes | In the README; must also be in the PR |

Nothing beyond the design was added.

## Traceability

"AWS" means it passed in `make test-aws` run 2. "Offline" means it passed in my
`make test` run. Function names start with `test_`.

| Test-plan case | Test function | Passing |
|----------------|---------------|---------|
| TC01 | `tc01_key_is_customer_managed_enabled_and_symmetric` | AWS |
| TC02 | `tc02_rotation_is_on_every_365_days` | AWS |
| TC03 | `tc03_engineering_can_encrypt_and_decrypt` | AWS |
| TC04 | `tc04_engineering_can_describe_generate_data_key_and_re_encrypt` | AWS |
| TC05 | `tc05_engineering_is_denied_deleting_disabling_and_policy_changes`, `tc05_engineering_is_refused_reading_the_key_policy_rotation_and_tags` | AWS |
| TC06 | `tc06_engineering_is_denied_every_other_change_to_the_key` | AWS |
| TC07 | `tc07_control_engineering_is_allowed_encrypt_and_decrypt` | AWS |
| TC08 | `tc08_engineering_can_create_read_and_delete_an_encrypted_secret` | AWS |
| TC09 | `tc09_admin_can_read_the_key_policy` | AWS |
| TC10 | `tc10_admin_is_allowed_policy_changes_deletion_and_disabling` | AWS |
| TC11 | `tc11_exactly_the_three_expected_roles_are_allowed_to_decrypt` | AWS |
| TC12 | `tc12_key_policy_lets_no_unexpected_role_or_user_decrypt`, `tc12_key_policy_gives_engineering_no_control_of_the_key`, `tc12_no_grant_goes_to_an_unexpected_role_or_user` | AWS |
| TC13 | `tc13_recovery_role_is_allowed_policy_changes_and_decrypt` | AWS |
| TC14 | `tc14_engineering_may_create_grants_for_aws_resources` | AWS |
| TC15 | `tc15_engineering_may_not_create_other_grants` | AWS |
| TC16 | `tc16_missing_grant_context_does_not_count_as_true` | AWS |
| TC17 | `tc17_open_principals_are_limited_to_the_account` | AWS |
| TC18 | `tc18_no_foreign_principal_and_services_act_only_for_the_account` | AWS |
| TC19 | `tc19_key_policy_keeps_the_standard_account_statement` | AWS |
| TC20 | `tc20_engineering_can_create_a_core_banking_log_group_with_the_key` | AWS |
| TC21 | `tc21_engineering_cannot_create_another_log_group_with_the_key` | AWS |
| TC22 | `tc22_the_key_policy_refuses_the_log_group_even_for_admin` | AWS |
| TC23 | `tc23_rds_log_group_can_use_the_key` (2 runs) | AWS |
| TC24 | `tc24_near_miss_log_group_names_cannot_use_the_key` (3 runs) | AWS |
| TC25 | `tc25_boundary_denies_decrypt_to_a_role_engineering_created`, `tc25_control_same_role_may_decrypt_through_secrets_manager` | AWS |
| TC26 | `tc26_control_same_policy_without_boundary_allows_decrypt` | AWS |
| TC27 | `tc27_key_has_the_four_cost_tags` | AWS |
| TC28 | `tc28_root_looking_up_the_alias_plans_and_applies_as_engineering` | AWS |
| TC29 | `tc29_root_looking_up_the_alias_plans_as_admin` | AWS |
| TC30 | `tc30_plan_with_an_unknown_alias_fails_naming_the_alias` | AWS |
| TC31 | `tc31_no_hard_coded_kms_key_id_or_arn` | Offline |
| TC32 | `tc32_destroying_a_session_root_leaves_the_key_enabled` | AWS |
| TC33 | `tc33_only_the_foundation_root_declares_the_key_and_its_alias`, `tc33_alias_points_to_the_core_banking_key` | Offline |
| TC34 | `tc34_deletion_window_is_explicitly_30_days` | Offline |
| TC35 | `tc35_pr_states_the_keys_monthly_cost` (manual) | Pending: the PR does not exist yet |
| TC36 | `tc36_terraform_fmt_check_passes_for_every_root`, `tc36_init_without_backend_and_validate_pass_in_every_root`, `tc36_provider_lock_file_is_committed_for_all_platforms` | Offline |
| TC37 | `tc37_foundation_plan_shows_no_changes` | AWS |
| TC38 | `tc38_key_policy_can_be_extended_without_replacing_the_key` (manual) | Checked by me: 0 to add, 1 to change, 0 to destroy; the key is updated in place |
| TC39 | `tc39_abc_3_offline_tests_pass_with_the_new_roots` | Offline |
| TC40 | `tc40_make_test_passes_without_credentials_and_validates_foundation`, `tc40_every_abc_4_aws_test_is_skipped_in_make_test`, `tc40_make_lint_passes` | Offline |
| TC41 | `tc41_terraform_state_is_still_encrypted_with_aes256` | AWS |
| TC42 | `tc42_bootstrap_plan_shows_no_changes` | AWS |
| TC43 | `tc43_abc_3_aws_tests_pass_beside_abc_4_test_resources` | AWS |
| TC44 | `tc44_teardown_leaves_nothing_behind` | AWS |

Every acceptance criterion has a passing test except AC8b, which is about the
PR's text. AC4 is met by the approved replacement, not as worded: the simulator
denies the three actions without the key policy, the live policy is exactly the
two expected statements, the key has no grants, and AWS refuses engineering's
live reads of the key's policy, rotation and tags.

## Test integrity

- The implementer's commit (aafb701) changes no test file.
- After the tester's first commit (b719577), only the tester's 28f00d8 changes
  tests. It replaces the one simulator check, as the owner approved, and removes
  the helper only that check used.
- ABC-3's checks are not weakened. Its offline `fmt` and `validate` tests now
  cover more roots, its shared helpers gained parameters that default to the old
  values, and `test_state_bucket_aws.py` is unchanged.

## Rules (branch, trailers, scope, dependencies)

- **Branch and trailers:** correct. Git reads `Story` and `Agent` on all four commits.
- **Scope:** only `infra/` and `docs/stories/ABC-4/` changed.
- **Dependencies:** none new. The AWS provider is the version bootstrap already uses.
- **Account and key IDs:** no account ID in the story folder or `infra/`, and no
  key ID in the Terraform code or `first-run.log`.
- **AWS leftovers:** no test state, roles, secrets or log groups.
- **Cost:** nothing billed by the hour.

## Must fix

None.

**The PR must contain** (it does not exist yet):

1. The key's monthly cost: about $1 plus requests (AC8b, TC35).
2. The AC4 deviation from design-feedback Round 2.
3. That the key had 0 grants at delivery, and that the plan after apply showed no changes.
4. The still uncommitted `design-feedback.md`, `run-log.md` and `first-run.log`,
   and this review. Round 2 is the only record of the owner's AC4 decision.

## Suggestions

1. **README, log group names:** section 8 does not say that CloudWatch Logs can
   use the key only for log groups starting with `/aws/rds/` or
   `/abc-bank/core-banking/`. ABC-6 will need this.
2. **README, introduction:** "The switch to the customer-managed KMS key follows
   ABC-4" now reads as if it is due. This story puts it out of scope, and this key
   is for core-banking data only. Say that no switch is planned yet.
3. **`make test` time:** it takes over 5 minutes, partly because ABC-3's TC43 and
   ABC-4's TC39/TC40 each run a nested `make test`. They could share one run.
4. **Temp folder name:** `ProbeRoots` still names its folder `abc-3-state-probe-`
   when ABC-4's tests use it.
