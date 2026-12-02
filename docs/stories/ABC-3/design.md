# Design: ABC-3 Terraform state storage for the ABC Bank account

## 1. Analysis

The story asks for one S3 bucket in the ABC Bank account (`us-east-1`) to hold
the state of every `abc-bank` Terraform root. The bucket needs locking,
versioning, TLS-only access, no public access, encryption at rest, the four
cost tags, and a policy that lets in only the Administrator role, the
ABCBankEngineering role and `OrganizationAccountAccessRole`. The bucket is
created by its own root, `infra/bootstrap/`. Once the bucket exists, that
root's state is moved into it. The story does not cover state for the other
accounts, the switch to the customer-managed key (ABC-4), or CI access.

This is the first Terraform and the first code in the repo, so the design also
sets the pattern later roots follow: root layout, backend block, version
pinning, tagging, and the `Makefile` targets `test` and `lint` (AGENTS.md).
The design mirrors the `bootstrap/` root FND-3 delivered in `aws-foundations`.
That root is proven in use, and it already uses the S3-native locking that
FND-3's engineering role grants assume.

**Contract inherited from FND-3** (read from `aws-foundations/organization/`,
which this design does not change):

| Fact | Value | Source |
|---|---|---|
| Bucket name the engineering role is scoped to | `abc-bank-offers-platform` | `variables.tf` `abc_bank_state_bucket` |
| Engineering role's bucket rights | `s3:ListBucket`, `s3:GetBucketLocation` on the bucket; `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` on `bucket/*`. No DynamoDB, no `s3:*Version*`, no `s3:GetBucket*` config reads, no `iam:Simulate*` | `policies.tf` `StateBucket`, `StateObjects` |
| Permission set names (SSO role name prefix) | `Administrator`, `ABCBankEngineering`. Roles are `role/aws-reserved/sso.amazonaws.com/[<region>/]AWSReservedSSO_<name>_<hash>` | `identity_center.tf` |
| Recovery role | `OrganizationAccountAccessRole`, path `/`, AdministratorAccess | `main.tf` (`role_name`) |
| Roles the engineering role can create | Path `/eng/` (and `dms-vpc-role`, `dms-cloudwatch-logs-role` at `/`), with `EngineeringPermissionsBoundary`. The boundary is capped to the engineering role, so it **includes** this bucket | `policies.tf` locals |
| CLI profiles | `fnd-abc-bank-admin` (Administrator), `fnd-abc-bank-engineering` (ABCBankEngineering) | `aws-foundations/README.md` "CLI profiles" |

Consequences: the lock store has to be S3-native (`use_lockfile`), because the
engineering role has no DynamoDB rights. The lock object `<key>.tflock` is
covered by `bucket/*`. Bounded `/eng/` roles would reach state unless the
bucket policy denies them (story review Q2).

## 2. Impact

| Component | Files | Change |
|---|---|---|
| Bootstrap root (new, long-lived) | `infra/bootstrap/{versions,providers,variables,main,outputs,backend}.tf`, `infra/bootstrap/.terraform.lock.hcl` | Creates the bucket and its versioning, encryption, public-access block, ownership controls and policy |
| Throwaway test root (new, test fixture) | `infra/tests/fixtures/state_probe/{versions,variables,main,backend}.tf` | Has no AWS resources. Used by AC2, AC3, AC4 and AC8 under a unique state key per run |
| Tests (new) | `infra/tests/conftest.py`, `infra/tests/test_terraform_config.py` (offline), `infra/tests/test_state_bucket_aws.py` (real AWS) | Pytest tests |
| Docs (new) | `infra/README.md` | Setup from an empty account, the backend block for new roots, state rules, restore steps, recovery |
| Build (new) | `Makefile`, `pyproject.toml`, `requirements-dev.txt` | `make test`, `make lint`, `make test-aws`. Pytest marker, ruff settings, pinned dev dependencies |

No existing files change. `.gitignore` already excludes state, `.terraform/`
and plans. `.terraform.lock.hcl` is committed, as in `aws-foundations`.

## 3. Contract

### 3.1 Root layout (the pattern for every later root)

Each root is a directory under `infra/` that holds:

| File | Content |
|---|---|
| `versions.tf` | `required_version = ">= 1.10, < 2.0"` (1.10 is the first version with `use_lockfile`). `hashicorp/aws` `version = "~> 6.0"` |
| `providers.tf` | `provider "aws" { region = "us-east-1"; default_tags { tags = var.cost_tags } }`. No `profile`: credentials come from `AWS_PROFILE` |
| `variables.tf` | Every variable has `description` and `type`. Always includes `cost_tags` (map(string)), whose default is exactly `{data-product = "abc-bank", environment = "dev", owner = "Lakshmi100", cost-center = "offers-platform-portfolio"}` |
| `backend.tf` | The backend block in 3.2 |
| `main.tf` (or files split by concern) | Resources. No literal account IDs: use `data.aws_caller_identity` and `data.aws_partition`. Look up other roots' resources by name, alias or tag |
| `outputs.tf` | Every output has `description` |
| `.terraform.lock.hcl` | Committed. Generated with `terraform providers lock -platform=darwin_arm64 -platform=linux_amd64` |

Tags go through the provider's `default_tags`, never per resource. In this
story only `aws_s3_bucket` is taggable; the bucket sub-resources are not.

### 3.2 Backend block (copied into every root)

```hcl
terraform {
  backend "s3" {
    bucket       = "abc-bank-offers-platform"
    key          = "<root path relative to infra/>/terraform.tfstate"
    region       = "us-east-1"
    use_lockfile = true
    encrypt      = true
  }
}
```

- Keys follow the root's path: `bootstrap/terraform.tfstate`, then for example
  `foundation/terraform.tfstate` and `core-banking-db/terraform.tfstate`. One
  key per root. Keys are never shared or nested in each other's prefix.
- Not allowed: `dynamodb_table`, `profile`, `role_arn`, `access_key`,
  `secret_key`, `kms_key_id`.
- The lock object is `<key>.tflock` in the same bucket. Terraform's default
  `-lock-timeout=0s` makes a second run fail at once with "Error acquiring the
  state lock" (AC3).
- Fixture exception: `infra/tests/fixtures/state_probe/backend.tf` leaves out
  `key`. The test passes it with
  `-backend-config=key=tests/abc-3/<run-id>/terraform.tfstate`, where
  `<run-id>` is a UTC timestamp plus a random suffix.

### 3.3 Bootstrap resources (`infra/bootstrap/`)

Variables:

| Name | Type | Default | Purpose |
|---|---|---|---|
| `state_bucket_name` | string | `"abc-bank-offers-platform"` | Must equal the backend `bucket` and FND-3's `abc_bank_state_bucket` |
| `administrator_permission_set_name` | string | `"Administrator"` | SSO role name pattern allowed by the bucket policy |
| `engineering_permission_set_name` | string | `"ABCBankEngineering"` | Same, for the engineering role |
| `recovery_role_name` | string | `"OrganizationAccountAccessRole"` | Recovery role allowed by the bucket policy |
| `cost_tags` | map(string) | the four AGENTS.md values | Provider `default_tags` |

Resources:

| Resource | Settings |
|---|---|
| `aws_s3_bucket.state` | `bucket = var.state_bucket_name`, `force_destroy = false`, `lifecycle { prevent_destroy = true }` |
| `aws_s3_bucket_versioning.state` | `status = "Enabled"`. No lifecycle rule, so every noncurrent version is kept (R3) |
| `aws_s3_bucket_server_side_encryption_configuration.state` | `sse_algorithm = "AES256"` (SSE-S3; see Open question Q3) |
| `aws_s3_bucket_public_access_block.state` | All four settings `true` |
| `aws_s3_bucket_ownership_controls.state` | `object_ownership = "BucketOwnerEnforced"` (ACLs disabled) |
| `aws_s3_bucket_policy.state` | Policy below. `depends_on` the public-access block |

Bucket policy. Both statements apply to `arn:<p>:s3:::<bucket>` and
`arn:<p>:s3:::<bucket>/*`, with `Principal "*"` and `Action "s3:*"`:

1. `DenyInsecureTransport`: Deny when `Bool aws:SecureTransport = false`.
2. `DenyAllButStatePrincipals`: Deny when `ArnNotLike aws:PrincipalArn` matches
   none of:
   - `arn:<p>:iam::<acct>:role/aws-reserved/sso.amazonaws.com/*AWSReservedSSO_Administrator_*`
   - `arn:<p>:iam::<acct>:role/aws-reserved/sso.amazonaws.com/*AWSReservedSSO_ABCBankEngineering_*`
   - `arn:<p>:iam::<acct>:role/OrganizationAccountAccessRole`

`<acct>` comes from `data.aws_caller_identity` and `<p>` from
`data.aws_partition`. The policy has no Allow statements: access comes from
the roles' identity policies, and the deny takes away everyone else's. That
includes bounded `/eng/` roles, roles at `/`, service-linked roles and the
account root user. The root user can still delete a bucket policy that locks
everyone out (see README "Recovery").

Outputs: `state_bucket_name`, `state_bucket_arn`.

Lifecycle: long-lived. No session root may reference the bucket in a
destroyable resource. `prevent_destroy` makes `terraform destroy` in bootstrap
fail. The fixture root has no AWS resources, so destroying it can only remove
its own state.

### 3.4 Throwaway test root (`infra/tests/fixtures/state_probe/`)

- `variable "revision"` (string, default `"1"`) and `variable "hold_seconds"`
  (number, default `0`).
- `resource "terraform_data" "probe"` with `input = var.revision` and a
  `local-exec` provisioner `sleep ${var.hold_seconds}`, triggered by
  `revision`. It holds the lock for AC3 and creates nothing billable.
- The partial backend from 3.2. No AWS provider block, so there are no
  resources to tag.

### 3.5 `infra/README.md` sections

1. **Prerequisites:** Terraform >= 1.10, AWS CLI v2, the `fnd-abc-bank-admin`
   profile. Check the account with `aws sts get-caller-identity`, comparing
   against the ABC Bank ID in the `aws-foundations` `organization/` outputs.
2. **Bootstrap from an empty account (AC1):**
   1. Name check: `aws s3api head-bucket --bucket abc-bank-offers-platform`
      must return 404. A 403 means someone else owns the name: stop (Q1).
   2. Move `backend.tf` aside, then run `terraform init` and
      `terraform apply` with local state.
   3. Restore `backend.tf` and run `terraform init -migrate-state -force-copy`.
   4. Delete the local `terraform.tfstate*`.
   5. Check with `terraform state list`.
3. **Using the bucket from a new root:** the 3.2 block and the key rule.
4. **State rules:** no secrets in state (Q4); use the engineering profile for
   session roots and the admin profile for bootstrap and long-lived roots.
5. **Restoring a damaged state (R3):** as admin, run `list-object-versions`
   for the key, then `copy-object --copy-source <bucket>/<key>?versionId=<id>`
   onto the same key.
6. **Recovery:** if the policy locks everyone out, `OrganizationAccountAccessRole`
   still has access. As a last resort, the account root user deletes the
   bucket policy and re-applies bootstrap.
7. **Cost:** expected monthly cost (see 3.7).

### 3.6 Makefile, Python tooling and tests

```make
TF_ROOTS := $(shell find infra -name versions.tf -not -path '*/.terraform/*' -exec dirname {} \; | sort)

test:      # offline: terraform validate for every root, then pytest
	for each root: terraform -chdir=$root init -backend=false -input=false && terraform -chdir=$root validate
	python -m pytest
lint:
	ruff check . && ruff format --check . && terraform fmt -check -recursive
test-aws:  # real AWS, only when the story says so (ABC-3 does)
	ABC_RUN_AWS_TESTS=1 python -m pytest -m aws infra/tests
```

- `requirements-dev.txt`, all pinned with `~=`: `pytest`, `ruff`, `boto3`,
  `python-hcl2`. These are new dependencies and the PR lists them.
- `pyproject.toml`: pytest `testpaths = ["infra/tests"]`, marker
  `aws: needs real AWS`; ruff `target-version = "py311"`,
  `select = ["E", "F", "I", "B"]` (B covers B904, required by the style
  guide).
- `conftest.py` skips every `aws`-marked test unless `ABC_RUN_AWS_TESTS=1`, so
  a bare `pytest` never reaches AWS. Profiles come from
  `ABC_BANK_ADMIN_PROFILE` (default `fnd-abc-bank-admin`) and
  `ABC_BANK_ENGINEERING_PROFILE` (default `fnd-abc-bank-engineering`). Before
  anything else it checks that both profiles resolve to the same account.

Offline tests (`test_terraform_config.py`, parsed with `python-hcl2`). They
run on every root, so later roots are checked too:
- Each `backend.tf` matches 3.2: bucket, region, `use_lockfile = true`,
  `encrypt = true`, no forbidden arguments, key equal to
  `<path relative to infra/>/terraform.tfstate`, keys unique. Fixtures under
  `infra/tests/` have no key.
- Bootstrap `state_bucket_name` default equals the backend bucket and
  `abc-bank-offers-platform`.
- Each `versions.tf` pins as in 3.1. Each `cost_tags` default equals the four
  AGENTS.md values. No 12-digit literal appears in any `.tf` file.
- The bootstrap bucket has `prevent_destroy = true` and `force_destroy = false`.

Real-AWS tests (`test_state_bucket_aws.py`, marker `aws`). AC2, AC3, AC4 and
AC8 run Terraform with the **engineering** profile, so they also exercise its
real access. Bucket reads, version listing and the simulator run as **admin**,
because the engineering role has no rights for them.

| AC | Check |
|---|---|
| AC2 | Fixture `init` with a unique key, then `apply`. `head-object` on the key succeeds |
| AC2a | In a fresh `git clone` of the branch in a temp dir, `terraform -chdir=infra/bootstrap init` and then `state list` lists `aws_s3_bucket.state` |
| AC3 | Start an apply with `hold_seconds=30`. Once `<key>.tflock` exists, a second apply exits non-zero with "Error acquiring the state lock" in stderr |
| AC4 | Two applies with `revision=1` then `revision=2`. `list-object-versions --prefix <key>` returns 2 or more versions of the key itself |
| AC5 | `get-public-access-block` shows all four `true`. The simulator shows the admin role denied with `aws:SecureTransport=false` |
| AC6 | `get-bucket-encryption` shows `SSEAlgorithm == "AES256"` |
| AC7 | `get-bucket-tagging` equals the four tags exactly |
| AC7a | See below |
| AC8 | Snapshot every `*/terraform.tfstate` key, then fixture `destroy`. `head-bucket` succeeds, and every key in the snapshot (including `bootstrap/terraform.tfstate`) still exists |
| AC9 | `make lint` and `make test` |

AC7a runs `aws iam simulate-principal-policy` for each role with:
- `--action-names s3:GetObject s3:PutObject`
- `--resource-arns arn:aws:s3:::abc-bank-offers-platform/bootstrap/terraform.tfstate`
- `--resource-policy <live bucket policy>`
- `--resource-owner arn:aws:iam::<acct>:root`
- `--context-entries` `aws:PrincipalArn=<role ARN>` and `aws:SecureTransport=true`

The SSO role ARNs are found with `iam list-roles --path-prefix /aws-reserved/sso.amazonaws.com/`.

- **Allowed:** the Administrator SSO role, the ABCBankEngineering SSO role, and
  `OrganizationAccountAccessRole`.
- **Denied:**
  - `/eng/abc-3-state-probe`: created by the test with the engineering
    profile. It carries `EngineeringPermissionsBoundary` and an inline policy
    granting `s3:GetObject`/`s3:PutObject` on `bucket/*`.
  - `/abc-3-state-probe-other`: created with the admin profile, with the same
    inline policy and no boundary.

  Both probes trust only the account root, are free, and are deleted in
  teardown.

Teardown: every `aws` test deletes what it created in a `finally`/fixture
teardown. That covers fixture state versions and delete markers under
`tests/abc-3/<run-id>/` (as admin), the probe roles, and the temp clone.
Nothing billable is created.

### 3.7 Cost (AC8a)

There are no hourly resources. Storage is under 1 MB of state plus versions,
which comes to under $0.01. Requests come to a few thousand PUT/GET/LIST per
month, under $0.05. SSE-S3 is free. **Expected: under $0.10 per month.** The
session cost of the AWS tests is under $0.01.

## 4. Data model

The state files are Terraform JSON, one per root at the 3.2 key, plus a
transient `<key>.tflock`. There is no existing data. State holds resource
identifiers and configuration, not personal or card data. Secrets are
covered by Q4. Downstream CDC is not affected.

## 5. Risks

| Risk | Mitigation and detection |
|---|---|
| `abc-bank-offers-platform` is taken globally | The README name check stops before apply (Q1). Apply would fail with `BucketAlreadyExists` |
| Bootstrap applied in the wrong account takes the global name there | README account check before apply. AC7a and the conftest account check would fail |
| A wrong ARN pattern in the policy locks out admin or engineering | AC7a simulates the live policy. Recovery through `OrganizationAccountAccessRole`, then root deleting the policy |
| A later root copies the backend with a wrong or shared key, or uses DynamoDB | The offline backend tests run on every root under `make test` |
| Each lock adds a noncurrent `.tflock` version and a delete marker, kept for ever | Only bytes each. Cost stays far under budget. Revisit if the version count grows (not a story requirement) |
| SSO role paths may include a region segment | The policy pattern uses `sso.amazonaws.com/*AWSReservedSSO_<name>_*`, as in FND-3. AC7a uses the real ARNs |
| The engineering role cannot read versions or restore state | Intended: history can't be deleted from the engineering role (R3). Restores use admin (README) |

## 6. Open questions

| # | Question | Recommended assumption |
|---|---|---|
| Q1 | Must the bucket be `abc-bank-offers-platform`? What if the name is taken? | Yes. It is FND-3's existing grant (`abc_bank_state_bucket` default). If taken, stop and reopen FND-3 to change the grant and the name together. Never pick another name in ABC-3 alone |
| Q2 | Which roles does AC7a show as denied? Must bounded `/eng/` roles be denied? | Deny them. The bucket policy is an allowlist deny (3.3), so only Administrator, ABCBankEngineering and `OrganizationAccountAccessRole` get in. AC7a checks two probe roles: `/eng/` with the boundary, and `/` without. Service-linked roles and the root user are denied too, which is stricter than the story requires |
| Q3 | SSE-S3 (`AES256`) or SSE-KMS with `aws/s3`? | SSE-S3 `AES256`. It matches FND-3's bootstrap, is free, needs no KMS permissions, and AC6 expects `AES256` exactly. The CMK switch stays with the ABC-4 follow-up |
| Q4 | May state hold secrets (for example an RDS master password from ABC-6)? | No. Later roots keep secrets out of state (RDS `manage_master_user_password = true`, write-only or ephemeral arguments). `infra/README.md` "State rules" records the rule. The bucket's controls stay the same either way |

## 7. Sequence diagram (bootstrap first run, AC1 and AC2a)

```mermaid
sequenceDiagram
  participant E as Engineer (fnd-abc-bank-admin)
  participant TF as terraform (infra/bootstrap)
  participant S3 as S3 abc-bank-offers-platform
  E->>TF: move backend.tf aside; init; apply
  TF->>S3: create bucket, versioning, SSE, PAB, ownership, policy
  E->>TF: restore backend.tf; init -migrate-state -force-copy
  TF->>S3: PUT bootstrap/terraform.tfstate (lock via .tflock)
  E->>E: delete local terraform.tfstate*
  E->>TF: fresh clone: init; state list
  TF->>S3: GET bootstrap/terraform.tfstate
```

## 8. Decision record

- **D1 Locking: S3-native `use_lockfile` instead of a DynamoDB table.**
  FND-3 gives the engineering role no DynamoDB rights, so a DynamoDB lock
  table would block every session root. It would also be one more resource
  to tag and pay for. HashiCorp deprecates DynamoDB locking. The cost is a
  Terraform >= 1.10 requirement.
- **D2 Bootstrap state: local first apply, then `-migrate-state`.** This
  mirrors FND-3. The other options were a separate bucket for bootstrap state
  (adds cost, and the problem repeats) or keeping bootstrap state local
  (against R4).
- **D3 Access: allowlist deny on `aws:PrincipalArn` in the bucket policy**,
  rather than relying on identity policies alone. Identity policies can't stop
  bounded `/eng/` roles, whose boundary includes this bucket.
- **D4 Tests: pytest + boto3 + python-hcl2**, not bash as in `aws-foundations`,
  because AGENTS.md sets pytest. The offline config tests make the pattern
  enforceable for later roots.
