# Design: ABC-5 Private network for the ABC Bank account

## 1. Analysis

The story asks for a long-lived, free private network in `us-east-1`: one VPC
with two private subnets in two Availability Zones, no internet path, an S3
gateway endpoint limited to the organization's buckets and a named list of
AWS-owned buckets, an empty default security group, and the account's default
VPC deleted. Other roots find the network by tag. The network goes in
`infra/foundation/` beside the ABC-4 key (ABC-4 decision D1), and must leave the
key and alias untouched. It does not ask for interface endpoints, flow logs, a
DynamoDB endpoint, IPv6, or anything billed by the hour.

**FND-3 contract** (`aws-foundations/organization/policies.tf`): only
Administrator (`AdministratorAccess`) can create the VPC, subnets, route tables
and endpoint and delete the default VPC, so foundation is applied and the
default VPC deleted as `fnd-abc-bank-admin`. ABCBankEngineering has `Ec2Read`
(`ec2:Describe*`, `ec2:Get*`), state access (`StateBucket`, `StateObjects`) and
`Ec2Session`, which includes security group rule changes and
`ModifyVpcEndpoint` but no VPC, subnet, route table or gateway actions. No SCP
applies to the ABC Bank account.

## 2. Impact

| Component | Files | Change |
|---|---|---|
| Foundation root | `infra/foundation/network.tf` (new), `variables.tf`, `outputs.tf` | Network resources, three variables, three outputs. `kms.tf`, `main.tf`, `providers.tf`, `versions.tf`, `backend.tf` and `.terraform.lock.hcl` do **not** change |
| Lookup fixture (new) | `infra/tests/fixtures/network_lookup/{versions,providers,backend,variables,main}.tf`, `.terraform.lock.hcl` | Finds the VPC and subnets by tag (AC7, AC8) |
| Default VPC tool (new) | `infra/scripts/delete_default_vpc.py` | One-off guarded deletion (3.4) |
| Tests | `infra/tests/`: `network_support.py`, `test_network_config.py`, `test_network_aws.py`, `test_network_manual.py`, `test_default_vpc_tool.py`; edits to `infra_support.py`, `test_terraform_config.py`, `test_kms_key_config.py` (3.6) | New offline, `aws` and manual tests |
| Docs | `infra/README.md` (new section 9), `docs/stories/ABC-5/first-run.log` | Applying the network, lookup, default VPC step, cost; run evidence |

`infra/bootstrap/`, the `Makefile`, `requirements-dev.txt` and `aws-foundations`
do not change. No new dependency: the tool's tests use a hand-written fake EC2
client.

## 3. Contract

### 3.1 Resources in `infra/foundation/network.tf`

Every resource gets the cost tags from `default_tags`. A resource's own `tags`
holds only `Name` (and `tier` on subnets), never a cost-tag key (D3).

| Resource | Settings |
|---|---|
| `aws_vpc.main` | `cidr_block = var.vpc_cidr`; `enable_dns_support = true`; `enable_dns_hostnames = true` (RDS and ABC-6's interface endpoints need both); no IPv6; `tags = { Name = var.vpc_name }` |
| `aws_subnet.private` | `for_each = var.private_subnet_cidrs`; `availability_zone_id = each.key`; `cidr_block = each.value`; `map_public_ip_on_launch = false`; `assign_ipv6_address_on_creation = false`; `tags = { Name = "${var.vpc_name}-private-${each.key}", tier = "private" }` |
| `aws_route_table.private` | No `route` argument (only the implicit `local` route; the endpoint adds its own); `tags = { Name = "${var.vpc_name}-private" }` |
| `aws_route_table_association.private` | `for_each` over the subnets, to `aws_route_table.private` |
| `aws_default_route_table.main` | Adopts the main route table; `route = []`; `tags = { Name = "${var.vpc_name}-main-unused" }`. No subnet uses it |
| `aws_default_security_group.default` | No `ingress` or `egress` blocks, so adoption removes every rule (AC3b); `tags = { Name = "${var.vpc_name}-default-no-rules" }` |
| `aws_default_network_acl.default` | Adopts the default NACL with AWS's own default rules restated (rule 100, allow all, `0.0.0.0/0`, ingress and egress), `subnet_ids` = the private subnets; `tags = { Name = "${var.vpc_name}-default" }`. Adopted only so it is tagged (D5) |
| `aws_vpc_endpoint.s3` | `service_name = "com.amazonaws.${local.region}.s3"`; `vpc_endpoint_type = "Gateway"`; `route_table_ids = [aws_route_table.private.id]`; `policy` (3.2); `tags = { Name = "${var.vpc_name}-s3" }` |
| `data.aws_organizations_organization.current` | Gives the organization ID for 3.2 (D4). Read as Administrator |
| `data.aws_vpcs.default` | Top-level data source (not nested in the check block), filter `is-default = true`. A data source nested in a `check` block is deferred to apply, so `terraform plan -detailed-exitcode` would exit 2 even with no changes (`design-feedback.md`, round 2 item 1) |
| `check "no_default_vpc"` | Contains only the `assert`: `length(data.aws_vpcs.default.ids) == 0`, error message unchanged. Every later plan warns if a default VPC reappears (evidence for AC3d) |

No internet gateway, NAT gateway, egress-only gateway, public subnet, Elastic IP,
`prevent_destroy` on network resources, or `moved`/`removed`/`import` block.

| Variable | Type | Default |
|---|---|---|
| `vpc_name` | string | `"abc-bank"` |
| `vpc_cidr` | string | `"10.20.0.0/16"` |
| `private_subnet_cidrs` | map(string), AZ ID to CIDR | `{ "use1-az1" = "10.20.0.0/24", "use1-az2" = "10.20.1.0/24" }` |

A `/24` leaves 251 usable addresses; the gateway endpoint uses none, so each
subnet has 251 free after this story (AC3c needs 200). AZ IDs, not names, so the
choice is the same in every account; `use1-az3` is avoided because it lacks many
newer instance types. The rest of the `/16` is free for later subnets.

Outputs (each with a description): `vpc_id`, `private_subnet_ids` (map AZ ID to
subnet ID), `s3_endpoint_id`.

Teardown: none; long-lived. `terraform destroy` of foundation already fails on
the key's `prevent_destroy`.

### 3.2 S3 endpoint policy: exactly two statements

| Sid | Effect | Principal | Action | Resource | Condition |
|---|---|---|---|---|---|
| `OrganizationBuckets` | Allow | `*` | `s3:*` | `*` | `StringEquals aws:ResourceOrgID = <organization ID>` (from the data source) |
| `AwsOwnedBuckets` | Allow | `*` | `s3:GetObject` | `arn:aws:s3:::al2023-repos-us-east-1-de612dc2/*`, `arn:aws:s3:::amazon-ssm-us-east-1/*`, `arn:aws:s3:::aws-ssm-us-east-1/*` | None (dnf repository reads are anonymous, so no principal condition can apply) |

The AWS-owned names are a `local` in `network.tf` with a comment citing each
source. They are not a variable, so they can't be widened without a code change.

| Bucket | Purpose | Source (AWS documentation) |
|---|---|---|
| `al2023-repos-us-east-1-de612dc2` | AL2023 package repositories (dnf) | Amazon Linux 2023 User Guide, Kernel Live Patching, "Policy requirements" (https://docs.aws.amazon.com/linux/al2023/ug/live-patching.html): `arn:aws:s3:::al2023-repos-region-de612dc2/*`, "Amazon S3 bucket containing AL2023 repositories". The repository page (https://docs.aws.amazon.com/linux/al2023/ug/managing-repos-os-updates.html) shows the same bucket in its mirror URLs |
| `amazon-ssm-us-east-1` | SSM Agent install and update files | Systems Manager User Guide, SSM Agent technical details, "Required bucket permissions" (https://docs.aws.amazon.com/systems-manager/latest/userguide/ssm-agent-technical-details.html): `arn:aws:s3:::amazon-ssm-region/*`, "Required for updating SSM Agent installations" |
| `aws-ssm-us-east-1` | Modules used by SSM documents, including `AWS-UpdateSSMAgent` | Same SSM page and table: `arn:aws:s3:::aws-ssm-region/*`, "modules required for use with Systems Manager documents", with `AWS-UpdateSSMAgent` among the listed documents |

All three names were confirmed against these pages on 2026-12-10
(`design-feedback.md`, Q1). The SSM page's old URL
(`ssm-agent-minimum-s3-permissions.html`) redirects to the technical-details
page, which is the one cited.

**Which SSM page entries are taken.** The page lists many buckets as required.
The design takes the two that SSM Agent itself needs to install and update on
Linux: `amazon-ssm-*` (agent installation files) and `aws-ssm-*` (modules for
SSM documents, needed because `AWS-UpdateSSMAgent` uses it). It leaves out
entries for Windows (`aws-windows-downloads-*`), Distributor packages
(`amazon-ssm-packages-*`, `*-birdwatcher-prod`, `aws-ssm-distributor-file-*`),
document attachments (`aws-ssm-document-attachments-*`), Patch Manager
(`patch-baseline-snapshot-*`, `aws-patchmanager-macos-*`) and any other feature
bucket. Those belong to Systems Manager features, not the agent, and R2 and the
Dec 10 decision limit the list to the agent. AL2 repositories (`amazonlinux.*`,
`amazonlinux-2-repos-*`) are excluded by R2.

**Requests that name no bucket** (for example `ListBuckets`) carry no
`aws:ResourceOrgID`. `OrganizationBuckets` does not match them and
`AwsOwnedBuckets` names buckets, so the endpoint denies them. Nothing in scope
needs them. dnf and SSM Agent only read objects. A DMS S3 target writes to a
named bucket in the organization. RDS's own S3 traffic (backups, snapshots)
doesn't go through this VPC.

### 3.3 Lookup by tag, and the `network_lookup` fixture (AC7, AC8)

Contract for ABC-6 and later roots:

```hcl
data "aws_vpc" "core_banking" {
  tags = { Name = "abc-bank" }
}
data "aws_subnets" "private" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.core_banking.id]
  }
  tags = { tier = "private" }
}
```

These data sources only call `ec2:Describe*`, which engineering has.

The fixture holds this block (the name comes from a `vpc_name` variable with
default `"abc-bank"`), a `terraform_data.network` storing the VPC ID and the
sorted subnet IDs, and outputs `vpc_id` and `private_subnet_ids`. Like
`key_lookup` it has `cost_tags`, `default_tags`, a partial S3 backend with no
`key`, and a committed lock file for the three platforms. Tests copy it with
`ProbeRoots(s3_admin, NETWORK_LOOKUP_DIR, "tests/abc-5/")` and run it as
engineering (D1).

### 3.4 Deleting the default VPC (AC3d)

`infra/scripts/delete_default_vpc.py`, run once as Administrator (D2):

- **Arguments:** `--account-id <expected>` is required. `--delete` is optional;
  without it the run is a dry run. The region is fixed to `us-east-1` and can't
  be changed.
- **Refuses (exit 2, deletes nothing)** if the caller's account differs from
  `--account-id`, or if the default VPC holds any of these: network interfaces
  (which covers instances, RDS, Lambda, load balancers, endpoints and NAT),
  instances in any state, VPC endpoints, NAT gateways, peering connections that
  are not deleted, VPN gateways, transit gateway attachments, egress-only
  gateways, security groups other than `default`, or route tables and NACLs
  other than the main ones. The report names each blocker.
- **Deletes, in order:** detach and delete each internet gateway, delete each
  subnet, delete the VPC. AWS removes the default security group, NACL and main
  route table with the VPC.
- **No default VPC:** prints "no default VPC" and exits 0, so a re-run is safe.
- **Output:** one JSON report on stdout (account, region, VPC ID, CIDR,
  blockers, each deleted ID, `dry_run`). The dry run and the real run both go
  into `docs/stories/ABC-5/first-run.log`.
- **Undo:** `aws ec2 create-default-vpc` (Administrator) makes a new default VPC
  with new IDs. The README says so.

### 3.5 Keeping the KMS key and alias unchanged (AC8b)

1. **Code:** only the files in section 2 change. Offline tests check four
   things. No foundation block outside `kms.tf` refers to `aws_kms_*`. The
   foundation has no `moved`, `removed` or `import` block. `kms_key_alias`,
   `kms_log_group_prefixes` and `cost_tags` keep their defaults, and the
   existing ABC-4 key and alias tests still pass. Changing `default_tags` would
   update the key's tags, so `providers.tf` is not touched. The lock file is not
   regenerated, because the same provider covers the new resources.
2. **Before apply** (evidence in `first-run.log`): as admin, read the key's
   `KeyId`, `KeyState` and `CreationDate` from `describe-key --key-id
   alias/abc-bank-kms-key` and record them in this form, so the key ID is not
   published: `kms_key_id_sha256_before: <hex SHA-256 of the KeyId>`,
   `kms_key_created_before: <ISO time>`. Save the plan and check it with
   `terraform show -json`. Every `aws_kms_*` change must be `["no-op"]`, and
   every other change must be `["create"]` on a type from 3.1. If not, stop.
3. **After apply** (`aws` tests): the alias resolves to a key whose `KeyId`
   SHA-256 equals the recorded hash and whose `CreationDate` equals the recorded
   time, `KeyState` is `Enabled`, there is no `DeletionDate`, and `terraform
   plan -detailed-exitcode` in foundation, as admin, exits 0.

### 3.6 Existing tests the new resources affect

| Existing test | Effect and change |
|---|---|
| ABC-3 TC28 `test_tc28_no_resource_sets_its_own_tags` | **Fails** on the `Name`/`tier` tags. Replace it with `test_tc28_no_resource_tags_override_a_cost_tag`: a resource's `tags` must be a literal map with no cost-tag key (D3) |
| ABC-3 TC42 validate (parametrized) | Add `NETWORK_LOOKUP_DIR` (new constant in `infra_support.py`) |
| ABC-4 TC36 lock file (parametrized) | Add `network_lookup` |
| ABC-3 TC11, TC28 (`default_tags`), TC43, TC45, TC04; ABC-4 TC31, TC33, TC36 fmt/validate | Run on every root; pass if 3.1 and 3.3 are followed |
| ABC-4 TC39 (ABC-3 offline tests all pass) | Still holds after the TC28 replacement |
| ABC-4 TC37 (foundation plan, no changes) | Now covers the network too |
| ABC-4 `key_lookup` tests (TC28 to TC32) | Unchanged; the network has its own fixture so TC32's exact destroy plan still holds |
| `Makefile` `TF_ROOTS` | Picks up `network_lookup` through its `versions.tf`; `infra/scripts/` has no `.tf` file and is not a root |

### 3.7 Checks per criterion

| AC | Test (`aws` tests run as admin unless stated) |
|---|---|
| AC1, AC3c, AC4 | `describe-subnets` with `vpc-id`: exactly the two tagged subnets, two distinct AZ IDs, `AvailableIpAddressCount >= 200`, `MapPublicIpOnLaunch` false on every subnet in the VPC |
| AC2, AC3a | Every route table in the VPC: no route with an `igw-` gateway, a NAT gateway or an egress-only gateway. `describe-nat-gateways` and `describe-internet-gateways` (`attachment.vpc-id`) return none |
| AC3 | Live endpoint: type `Gateway`, `com.amazonaws.us-east-1.s3`, route tables equal the private subnets' table. The policy equals 3.2 exactly; the org ID equals `organizations describe-organization`; the AWS-owned list equals 3.2's three buckets, compared as a set. Offline: the same against the Terraform code |
| AC3b | `describe-security-group-rules` for the default group returns none |
| AC3d | `describe-vpcs --filters Name=is-default,Values=true` in `us-east-1` is empty. Offline: the tool's tests (refuses on each blocker type and on the wrong account, dry run deletes nothing, deletion order, no-VPC exit 0) |
| AC5 | Tagging API `get-resources` with the four tag filters contains all 8 taggable ARNs: VPC, 2 subnets, 2 route tables, endpoint, default security group, default NACL. Retry for up to 2 minutes |
| AC6, AC8a | Manual (skipped test with reason): the PR lists each resource type with its AWS pricing and states $0 a month |
| AC7 | Engineering: `plan` of a `network_lookup` copy succeeds, and the planned outputs equal the admin-observed VPC ID and subnet IDs. Control: as admin, `-var=vpc_name=abc-5-no-such-vpc` fails |
| AC8 | Engineering: apply the fixture, then check the destroy plan is exactly `terraform_data.network` delete, then destroy. The VPC, both subnets and the endpoint still exist with the same IDs. Teardown removes `tests/abc-5/` state as in ABC-4 |
| AC8b | 3.5 |
| AC9 | Existing TC41/TC42/TC36 plus `make test` and `make lint` |

### 3.8 Delivery order and cost

As admin: record the key (3.5 step 2) → plan and check it → apply → tool dry run
→ tool `--delete` → `plan -detailed-exitcode` (exit 0, no check warning) →
`make test-aws`.

VPC, subnets, route tables, associations, default SG and NACL, and the S3
gateway endpoint are all free. **Monthly cost: $0.** The tests create only
Terraform state objects (under $0.01).

## 4. Data model

No data or schema changes, and no personal or card data. The network is the
boundary for later stories. No CDC effect; DMS fits in the same subnets.

## 5. Risks

| Risk | Mitigation and detection |
|---|---|
| One of the three bucket names in 3.2 is wrong or the list is incomplete | All three confirmed against AWS documentation at the design gate (Q1, Q2, `design-feedback.md`); a wrong name only blocks dnf or agent updates (first seen in ABC-6), never widens access |
| Adopted defaults or the endpoint policy cause a permanent plan diff, failing AC8b | Post-apply `plan -detailed-exitcode` test; fix the code before merge |
| `aws_organizations_organization` fails in a member account | Seen at the first plan. Fallback: an `organization_id` variable validated as `^o-[a-z0-9]{10,32}$`, filled by the admin (design change through feedback) |
| A careless edit changes or replaces the key | 3.5: offline tests, the pre-apply plan gate, live key ID hash and date checks |
| Engineering later adds default security group rules or edits the endpoint policy (FND-3 allows both) | Not prevented; the admin plan shows the drift. The story requires the state at delivery |
| The tool deletes a VPC still in use | Refuses on any blocker; dry run first; Administrator only; recoverable with `create-default-vpc` |
| dnf reaches the repository through an S3 dual-stack hostname | The gateway route covers S3's IPv4 ranges; first live proof in ABC-6 |

## 6. Open questions

| # | Question | Recommended assumption |
|---|---|---|
| Q1 | Are `al2023-repos-us-east-1-de612dc2` and `amazon-ssm-us-east-1` the exact names on the cited AWS pages? | **Resolved** (`design-feedback.md`, Q1): both confirmed on 2026-12-10; URLs and quoted lines are in 3.2 and go into the `network.tf` comment and the PR |
| Q2 | Does the SSM page list any other bucket that the agent itself (not a feature) needs on Linux? | **Resolved** (`design-feedback.md`, round 1 item 1): yes, `aws-ssm-us-east-1` (`s3:GetObject` only), used by `AWS-UpdateSSMAgent`; added to 3.2 |
| Q3 | Which AWS-created defaults count as "created by the story" for AC5? | **Accepted:** the main route table, default security group and default NACL: adopted and tagged (8 resources in all) |
| Q4 | Must the VPC CIDR avoid the Offers Platform's ranges? | **Accepted:** no peering is planned, and DMS reaches its targets through AWS endpoints. `10.20.0.0/16` |
| Q5 | AC8b's "same key ARN": compared with what? | **Accepted:** the SHA-256 of the `KeyId` and the `CreationDate` recorded before apply in `first-run.log`; the key ID itself is not published (3.5; `design-feedback.md`, round 3) |
| Q6 | May ABC-5 replace ABC-3's TC28 test? | **Accepted:** yes. AGENTS.md requires lookup by name or tag, which needs per-resource `Name` tags; the replacement keeps its purpose (no resource overrides a cost tag) |
| Q7 | R3: "No technical control prevents one being attached later" doesn't match FND-3, where only Administrator can attach a gateway | **Accepted:** no design change. Owner may reword R3 |

## 8. Decision record

**D1 The lookup fixture uses the S3 backend, as engineering.** The other option
was a local backend through an override file. That one depends on no state
access, but it breaks the TC11 rule that every root uses the S3 backend, and it
tests less than ABC-6 needs. Engineering's state access is FND-3's
`StateBucket`/`StateObjects` plus the bucket policy's engineering pattern. It is
already proven live by ABC-3's probe tests and ABC-4's `key_lookup`, under its
own `tests/<story>/` prefix. ABC-6 will need the same access as engineering, so
the fixture tests exactly that. Trade-off: if that access broke, AC7 would fail
for a reason other than the lookup. The test's message names the init step
separately to make that clear.

**D2 The default VPC is deleted by a guarded one-off script, not Terraform.**
Terraform's `aws_default_vpc` with `force_destroy` means adopting the VPC and
then destroying it from a root that can't be destroyed. It also recreates the
VPC on a later apply if the block stays. A README runbook of CLI commands is
simpler but has no automatic refusal. The script gives a dry run, account and
in-use checks, and a JSON record. The `check` block keeps checking on every
plan. Trade-off: a small Python tool under `infra/` that isn't Terraform, with
offline tests.

**D3 Per-resource `Name`/`tier` tags, with ABC-3's TC28 replaced.** The other
option was `aws_ec2_tag` resources, which would pass TC28 as written. AWS's
provider warns that this causes permanent diffs on resources that also manage
tags (here through `default_tags`), which would fail AC8b. Trade-off: one ABC-3
test changes, and its purpose is kept.

**D4 The organization ID comes from `data "aws_organizations_organization"`,
not `${aws:PrincipalOrgID}`.** The policy variable needs no lookup. But a
principal from another organization, with its own credentials on an instance
here, would match it for its own buckets, which is the exfiltration path the
endpoint is meant to block. A literal ID also lets AC3 compare it exactly.
Trade-off: the plan needs `organizations:DescribeOrganization` (Administrator
has it) and the provider's member-account support (risk row 3).

**D5 The default NACL is adopted with AWS's default rules restated.** Leaving it
alone avoids any chance of blocking traffic, but then it is untagged and AC5
can't cover everything the VPC created. Adopting it without rules would block
all traffic. Trade-off: the rules are now in code and must match AWS's
defaults, which the post-apply plan test checks.
