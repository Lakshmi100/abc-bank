# Review: ABC-5 Private network for the ABC Bank account

**Verdict:** APPROVE

Must fix: 0. Suggestions: 7. Open questions for the owner/PR: 3.

Reviewed `main...HEAD` on branch `ABC-5-private-network` (commits ccea713,
fe37337, b786f88, 04393e4, 663fb74, 346b87e), plus the working-tree
`run-log.md` change and the untracked `first-run.log`, which the orchestrator
will commit.

## Design conformance

`infra/foundation/network.tf`, `variables.tf` and `outputs.tf` follow design 3.1
to 3.3 item by item:

- **3.1 resources.** `aws_vpc.main` (var CIDR, DNS support and host names, no
  IPv6, `Name` only). `aws_subnet.private` uses `for_each` over AZ ID, with
  `map_public_ip_on_launch = false`, no IPv6, and `Name` and `tier` tags.
  `aws_route_table.private` has no `route` and is associated with both subnets.
  `aws_default_route_table.main` has `route = []`. `aws_default_security_group`
  has no ingress or egress blocks. `aws_default_network_acl` restates rule 100
  allow-all in both directions on the private subnets (D5).
  `aws_vpc_endpoint.s3` is a Gateway endpoint on the private route table.
  `data.aws_organizations_organization.current` is present. After round 2,
  `data.aws_vpcs.default` is top level and `check "no_default_vpc"` holds only
  the assert, with the error message unchanged (346b87e). There is no IGW, NAT,
  EIGW, EIP, `prevent_destroy`, `moved`, `removed` or `import`.
- **Variables and outputs.** `vpc_name`, `vpc_cidr` and `private_subnet_cidrs`
  have the types and defaults the design gives, and each is documented. The
  outputs `vpc_id`, `private_subnet_ids` (map from AZ ID) and `s3_endpoint_id`
  each have a description.
- **3.2 policy.** Exactly two statements. `OrganizationBuckets` allows `s3:*`
  on `*` with `StringEquals aws:ResourceOrgID`, using the org ID from the data
  source. `AwsOwnedBuckets` allows `s3:GetObject` on the three `/*` ARNs. The
  bucket list is a `local` with a citation for each bucket.
- **3.3 fixture.** `network_lookup` matches the contract block. It has the
  `>= 2` postcondition, `terraform_data.network`, a partial S3 backend with no
  key, `default_tags`, and a lock file for three platforms.
- **3.4 tool.** `--account-id` is required, the run is a dry run unless
  `--delete` is given, the region is pinned to `us-east-1` and
  `allow_abbrev=False` is set. It exits 2 on a wrong account or on any of the
  11 listed blocker kinds, and a dry run with blockers also refuses. It deletes
  in the order IGW detach/delete, subnets, VPC. It exits 0 when there is no
  default VPC, and prints one JSON report. The report has a few more fields
  than the design lists (see suggestions).
- **3.5 KMS protection.** `kms.tf`, `main.tf`, `providers.tf`, `versions.tf`,
  `backend.tf` and `.terraform.lock.hcl` are unchanged versus `main` (empty
  `git diff --stat main...HEAD` on all of them). No new reference to
  `aws_kms_*` exists outside `kms.tf`.
- **3.6.** The changes to existing tests are exactly the ones the design lists:
  the TC28 replacement, `NETWORK_LOOKUP_DIR` in `infra_support.py`, ABC-3 TC42
  and ABC-4 TC36.

Nothing extra was found beyond the report fields noted below.

## Traceability

Every test-plan case TC01 to TC55 has at least one test whose name carries its
ID (checked by script; none is missing). There are also 42 `test_design_3_x_*`
checks. Offline results come from this review's `make test` run. Real-AWS
results come from the orchestrator's runs: round 1 `make test-aws` gave 121
passed, 5 failed, 1 skipped. Round 2 re-ran the 5 failures (TC37 of ABC-4,
TC39, TC44, TC48, TC51), and all 5 passed. I did not re-run AWS tests.

| Test-plan case | Test function | Passing |
|----------------|---------------|---------|
| TC01 | `test_tc01_one_available_vpc_with_subnets_in_two_zones` | yes (AWS r1) |
| TC02 | `test_tc02_every_subnet_in_the_vpc_is_a_private_subnet` | yes (AWS r1) |
| TC03 | `test_tc03_rds_accepts_the_private_subnets_for_a_db_subnet_group` | yes (AWS r1) |
| TC04 | `test_tc04_dms_accepts_the_private_subnets_for_a_replication_subnet_group` | yes, or the one skip in r1 (no `dms-vpc-role`, as the plan's Q7 allows); confirm which |
| TC05 | `test_tc05_no_route_table_in_the_vpc_leads_out` | yes (AWS r1) |
| TC06 | `test_tc06_each_private_subnet_resolves_to_a_route_table_with_no_way_out` | yes (AWS r1) |
| TC07 | `test_tc07_the_vpc_has_no_nat_gateway_in_any_state` | yes (AWS r1) |
| TC08 | `test_tc08_no_gateway_eip_vpn_or_transit_attachment_in_any_root`, `test_tc08_no_route_to_an_open_destination_in_any_root` | yes (offline) |
| TC09 | `test_tc09_one_s3_gateway_endpoint_on_every_private_route_table` | yes (AWS r1) |
| TC10 | `test_tc10_each_private_route_table_routes_the_s3_prefix_list_to_the_endpoint` | yes (AWS r1) |
| TC11 | `test_tc11_policy_allows_the_organizations_buckets_with_string_equals` | yes (AWS r1) |
| TC12 | `test_tc12_every_other_allow_names_only_aws_owned_buckets` | yes (AWS r1) |
| TC13 | `test_tc13_aws_owned_buckets_are_exactly_the_design_list` | yes (AWS r1) |
| TC14 | `test_tc14_no_aws_owned_bucket_is_amazon_linux_2_another_region_or_a_wildcard` | yes (AWS r1) |
| TC15 | `test_tc15_each_aws_owned_bucket_appears_on_its_cited_aws_page` | manual (skip); citations are in `network.tf` and design-feedback Q1 |
| TC16 | `test_tc16_an_organization_bucket_is_readable_from_the_private_subnets` | yes (AWS r1) |
| TC17 | `test_tc17_a_bucket_outside_the_organization_is_refused_by_the_endpoint` | yes (AWS r1) |
| TC18 | `test_tc18_aws_owned_repository_objects_are_readable_from_the_private_subnets` | yes (AWS r1) |
| TC19 | `test_tc19_nothing_in_the_private_subnets_reaches_the_internet` | yes (AWS r1) |
| TC20 | `test_tc20_no_internet_or_egress_only_gateway_is_attached` | yes (AWS r1) |
| TC21 | `test_tc21_no_vpn_transit_gateway_or_peering_connection` | yes (AWS r1) |
| TC22 | `test_tc22_nothing_in_the_vpc_has_a_public_or_elastic_ip` | yes (AWS r1) |
| TC23 | `test_tc23_default_security_group_has_no_rules` | yes (AWS r1) |
| TC24 | `test_tc24_each_private_subnet_has_at_least_200_free_addresses` | yes (AWS r1) |
| TC25 | `test_tc25_each_private_subnet_cidr_leaves_at_least_200_addresses`, `test_tc25_boundary_a_slash_24_is_enough_and_a_slash_25_is_not` | yes (offline) |
| TC26 | `test_tc26_there_is_no_default_vpc_in_us_east_1` | yes (AWS r1) |
| TC27 | `test_tc27_there_is_no_default_subnet_in_us_east_1` | yes (AWS r1) |
| TC28 | `test_tc28_no_root_declares_a_default_vpc_or_default_subnet`, `test_tc28_no_test_or_script_creates_a_default_vpc_or_subnet` | yes (offline) |
| TC29 | `test_tc29_default_vpc_deletion_is_recorded_in_the_pr` | manual (skip); see suggestion 1 |
| TC30 | `test_tc30_no_subnet_maps_public_ipv6_or_customer_owned_addresses` | yes (AWS r1) |
| TC31 | `test_tc31_no_subnet_maps_public_or_ipv6_addresses_on_launch` | yes (offline) |
| TC32 | `test_tc32_tagging_api_finds_every_network_resource_by_the_cost_tags` | yes (AWS r1) |
| TC33 | `test_tc33_every_network_resource_has_the_four_cost_tags` | yes (AWS r1) |
| TC34 | `test_tc34_foundation_state_holds_no_resource_billed_by_the_hour` | yes (AWS r1) |
| TC35 | `test_tc35_the_vpc_has_no_network_interface` | yes (AWS r1) |
| TC36 | `test_tc36_pr_lists_each_resource_type_with_its_pricing` | manual (skip); the PR must list each type with its pricing |
| TC37 | `test_tc37_lookup_root_plans_as_engineering_and_finds_the_network` | yes (AWS r1) |
| TC38 | `test_tc38_lookup_root_plans_as_admin_and_finds_the_same_network` | yes (AWS r1) |
| TC39 | `test_tc39_plan_with_an_unknown_vpc_name_fails_naming_the_lookup`, `test_tc39_plan_with_a_subnet_tag_matching_nothing_fails_naming_the_lookup` | yes (AWS r2, after the approved text fix) |
| TC40 | `test_tc40_the_lookup_can_only_find_this_network` | yes (AWS r1) |
| TC41 | `test_tc41_no_hard_coded_network_id_or_account_id_in_any_terraform` | yes (offline) |
| TC42 | `test_tc42_destroying_a_session_root_leaves_the_network_in_place` | yes (AWS r1) |
| TC43 | `test_tc43_only_the_long_lived_foundation_root_declares_the_network`, `test_tc43_other_roots_only_read_the_network_with_data_sources` | yes (offline) |
| TC44 | `test_tc44_foundation_plan_shows_no_changes_after_apply` | yes (AWS r2) |
| TC45 | `test_tc45_pr_states_the_network_costs_nothing_a_month` | manual (skip); README section 9 states $0, and the PR must say so too |
| TC46 | `test_tc46_key_is_the_same_enabled_key_older_than_the_endpoint` | yes (AWS r1) |
| TC47 | `test_tc47_exactly_one_alias_points_at_the_key` | yes (AWS r1) |
| TC48 | `test_tc48_foundation_plan_shows_no_changes` | yes (AWS r2) |
| TC49 | `test_tc49_key_and_alias_keep_their_state_addresses` | yes (AWS r1) |
| TC50 | `test_tc50_kms_tf_is_unchanged_from_main`, `test_tc50_abc_4_offline_tests_pass`, `test_tc50_abc_4_offline_tests_were_only_added_to` | yes (offline) |
| TC51 | `test_tc51_abc_3_and_abc_4_aws_tests_pass_beside_abc_5_resources` | yes (AWS r2) |
| TC52 | `test_tc52_*` (5 tests: fmt, validate, make test, make lint, aws tests skipped) | yes (offline) |
| TC53 | `test_tc53_abc_3_offline_tests_pass_with_the_network_present`, `test_tc53_abc_3_offline_tests_changed_only_by_the_tc28_replacement`, `test_tc53_shared_test_helpers_were_only_added_to` | yes (offline) |
| TC54 | `test_tc54_bootstrap_unchanged_and_network_state_encrypted_aes256` | yes (AWS r1) |
| TC55 | `test_tc55_teardown_leaves_nothing_and_the_network_unchanged` | yes (AWS r1); the orchestrator's cleanup check agrees |

AC coverage: every AC from AC1 to AC9 has at least one automated passing test,
except AC6 and AC8a. Those are partly manual (TC36, TC45), and TC34, TC35 and
TC08 automate the rest of AC6. AC3d has a passing live check (TC26, TC27) and
the offline tool tests (`test_design_3_4_*`).

## Test integrity

- The implementer commits (b786f88, 346b87e) touch no file under
  `infra/tests/`. They change only `infra/foundation/{network,variables,outputs}.tf`,
  `infra/scripts/delete_default_vpc.py` and `infra/README.md`.
- The round-2 test change (663fb74) was made by the tester, after the owner
  approved it (design-feedback.md, round 2 items 1 and 2). It is not weaker. The
  check-block test now also asserts that the check has no nested `data` block
  and that the condition reads `data.aws_vpcs.default.ids`. The TC39 change
  strips ANSI codes and matches the text Terraform actually prints, and adds
  `describe_result` to the failure message. The plan tests (TC44, TC48, TC51)
  were not changed.
- The edits to existing ABC-3 and ABC-4 tests in fe37337 are the ones design
  3.6 and D3 approve: TC28 is replaced so that its purpose (no resource
  overrides a cost tag) is kept and now also rejects non-literal `tags`, and
  `NETWORK_LOOKUP_DIR` is added to TC42 and TC36. TC53 and TC50 guard this
  ("changed only by the TC28 replacement", "only added to").
- There are no new `skip` or `xfail` marks apart from the four manual cases
  the plan defines.

## Rules (branch, trailers, scope, dependencies)

- **Branch:** `ABC-5-private-network` follows `<KEY>-short-description`.
- **Trailers:** all 6 commits have `Story: ABC-5` and `Agent: claude-code/<role>`
  in the final trailer block, together with `Co-Authored-By` and no blank line
  (checked with `%(trailers:key=...)`).
- **Scope:** changes are limited to `infra/foundation/` (new and additive files
  only), `infra/scripts/`, `infra/tests/`, `infra/README.md` and
  `docs/stories/ABC-5/`, as design section 2 lists. `Makefile`, `AGENTS.md`,
  `infra/bootstrap/`, `.claude/`, `.github/` and lint configuration are
  unchanged.
- **Dependencies:** none added. `requirements-dev.txt` is unchanged, the tool
  uses `boto3`, which is already present, and its tests use a hand-written fake.
- **AGENTS.md:** the four cost tags come through `default_tags`, and no
  resource sets a cost-tag key itself. There is no NAT gateway, no internet
  gateway and no public subnet or endpoint. The region is `us-east-1`, fixed in
  the provider and the script. No account ID is hard-coded in Terraform or
  Python (TC41, plus a grep for 12-digit numbers). The `0.0.0.0/0` in
  `network.tf` is only the NACL restating AWS's defaults (D5), not a route.
  Variables and outputs are documented. No state, `.tfvars`, `.env` or plan
  files are tracked. README section 9 covers apply, deletion, lookup and the
  $0 monthly cost.
- **Commands:** `make test PYTHON=python` gave **136 passed, 136 skipped**
  (13m13s, exit 0). `make lint PYTHON=python` passed: ruff check, ruff format
  --check (48 files) and `terraform fmt -check -recursive`, exit 0.
- **Long-lived root DoD:** the round-2 foundation plan run as Administrator
  exits 0 with "No changes" (first-run.log, orchestrator). Monthly cost is $0
  (README section 9); the PR must repeat it (AC8a).
- **Cleanup (orchestrator-verified):** no probe ENIs, Lambdas or test buckets
  remain. The state bucket holds only `bootstrap/` and `foundation/` state. The
  only VPC is the new non-default one. The KMS key has the same ID and creation
  date as first-run.log and is `Enabled`.

## Must fix

None.

## Suggestions

1. **The dry-run report is missing from first-run.log.** Design 3.4 says "the
   dry run and the real run both go into `docs/stories/ABC-5/first-run.log`",
   and README section 9 says "Keep both JSON reports". The log holds only the
   `--delete` report. TC29 also asks for "by which role", which the log states
   for the plan but not for the script run. The default VPC is gone, so the dry
   run can't be reproduced. The orchestrator should add a line to first-run.log
   or the PR saying whether a dry run was done and that the script ran as
   `fnd-abc-bank-admin`. Safety is not affected, because `--delete` checks
   blockers before deleting (`blockers: []` in the logged report).
2. **The JSON report has more fields than design 3.4 lists:**
   `expected_account`, `internet_gateways`, `subnets` and `message`. They are
   harmless and useful, but they go beyond the contract, so the PR should
   mention them.
3. **Long comment line in `network.tf`.** The comment above
   `data "aws_vpcs" "default"` is about 115 characters, while the rest of the
   file wraps at 80. `terraform fmt` does not check this.
4. **Weak type hints in the tool.** It types `ec2_client` as `object`. A
   `typing.Protocol` or `botocore.client.BaseClient` would document the shape
   better. This is minor.
5. **`find_default_vpc` returns `vpcs[0]` silently.** A region can only have
   one default VPC, so this is fine, but a short comment saying so would stop a
   later reader wondering about it.
6. **The tool's STS call is not caught.** If the credentials are expired or
   missing, the tool fails with a stack trace instead of a JSON report. Nothing
   has been deleted at that point, so it is not dangerous.
7. **Historical lines in first-run.log.** It still contains the round-1
   "plan exit=2" lines and the check-block warning. They are kept as history
   and the round-2 section follows them; keep them, but the PR should point to
   the round-2 lines as the AC8b evidence.

## Open questions for the owner (to go in the PR)

- **KMS key ID in first-run.log.** The bare key ID
  (`<key-id>`) is committed because TC46 reads
  `kms_key_id_before` from the file (design-feedback.md, round 2 item 3). The
  account ID is redacted. A key ID on its own is not a secret, but the owner
  should confirm that it is acceptable in a repo, alongside the VPC, subnet,
  route table, SG, NACL and endpoint IDs also in the log.
  *Resolved (design-feedback.md round 3): the log records the key ID's
  SHA-256 instead, and TC46 compares hashes. Resource IDs stay.*
- **Style exception.** `infra/scripts/delete_default_vpc.py`,
  `describe_all()`: `paginator.paginate(**parameters)` breaks
  python-style section 4 (`**dict` unpacking). It is justified in the code
  because the filter parameter's name varies (`Filters` versus `Filter`) and
  is left out when there are no filters. RULES.md DoD 3 requires it to be
  listed in the PR.
- **TC04's status.** Confirm whether the one skip in round 1 was TC04 (no
  `dms-vpc-role`) and say so in the PR.
