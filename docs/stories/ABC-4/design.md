# Design: ABC-4 Customer-managed KMS key for ABC Bank data

## 1. Analysis

The story asks for one long-lived, symmetric, customer-managed KMS key in the
ABC Bank account (`us-east-1`) for core-banking data: RDS, its secrets, its
exported logs and DMS. Other roots find it by alias. It does not cover
cross-account grants, the Offers Platform's keys, or moving Terraform state to
this key (bootstrap does not change).

**What FND-3 already grants on this key** (`aws-foundations/organization/policies.tf`):

| Who | Access | Condition |
|---|---|---|
| Engineering role (`KmsUse`) | `Encrypt`, `Decrypt`, `ReEncrypt*`, `GenerateDataKey*`, `DescribeKey` | Key has alias `alias/abc-bank-kms-key` (`kms:ResourceAliases`) |
| Engineering role (`KmsGrant`) | `CreateGrant` | Same alias, and `kms:GrantIsForAWSResource = true` |
| Roles engineering creates (`DenyDirectKmsUse` in the boundary) | Explicit deny on direct `Encrypt`, `Decrypt`, `ReEncrypt*`, `GenerateDataKey*` | Same alias, and no `kms:ViaService` |

The engineering role has no `kms:ListAliases`, `GetKeyPolicy`,
`GetKeyRotationStatus` or `iam:Simulate*`. Those checks run as administrator.

**Criteria that cannot be met, or prove little, as written:**

| Item | Problem | What this design does |
|---|---|---|
| R1 "alias that names its purpose" | FND-3 fixes the alias. It names the bank, not core banking | Uses FND-3's alias; the key's description names the purpose (Q3) |
| R3 "(through grants)" | Secrets Manager does not use grants | Each service uses its own method (3.3, Q4) |
| AC4 "with the key policy as resource policy" | AWS says the simulator does not support resource policies for roles, so a pass says nothing about the key policy | Runs it as written, and adds evidence that does count (3.5, Q1) |
| AC4c | The simulator never sees the key policy. If no other roles exist, the check is empty | Same added evidence, and an exact expected set (3.5, Q1) |
| AC4a "AWS services can use the key" | Proves Secrets Manager only. The grant path (RDS, DMS) is only simulated (AC4d) | First live proof of the grant path is ABC-6 |

Every other criterion can be met with what FND-3 delivers. AC7 needs the right
data source (3.4).

## 2. Impact

| Component | Files | Change |
|---|---|---|
| Foundation root (new, long-lived) | `infra/foundation/{versions,providers,backend,variables,main,kms,outputs}.tf`, `.terraform.lock.hcl` | The key and its alias. ABC-5 adds `network.tf` here (D1) |
| Test root (new fixture) | `infra/tests/fixtures/key_lookup/{versions,providers,backend,variables,main}.tf`, `.terraform.lock.hcl` | Looks the key up by alias (AC7, AC8) |
| Tests | `infra/tests/` | New offline and `aws` tests; small additions to the shared helpers (3.6) |
| Docs | `infra/README.md` | New section: applying foundation, looking up the key, cost |

`infra/bootstrap/`, the `Makefile` and `aws-foundations` do not change.

## 3. Contract

### 3.1 Root `infra/foundation/`

`versions.tf`, `providers.tf`, `backend.tf` and `cost_tags` are copied from
`infra/bootstrap/`, with backend key `foundation/terraform.tfstate`. The lock
file covers the three platforms in `infra/README.md` section 3. `main.tf` holds
the shared data sources (caller identity, partition, region); `kms.tf` holds
the key. It is applied with `fnd-abc-bank-admin`.

| Variable | Type | Default |
|---|---|---|
| `kms_key_alias` | string | `"abc-bank-kms-key"` (no `alias/` prefix; must equal FND-3's `abc_bank_kms_key_alias`) |
| `kms_log_group_prefixes` | list(string) | `["/aws/rds/", "/abc-bank/core-banking/"]` |
| `cost_tags` | map(string) | The four AGENTS.md values |

| Resource | Settings |
|---|---|
| `aws_kms_key.core_banking` | `description` names core-banking data; `key_usage = "ENCRYPT_DECRYPT"`; `customer_master_key_spec = "SYMMETRIC_DEFAULT"`; `enable_key_rotation = true`; `rotation_period_in_days = 365`; `deletion_window_in_days = 30`; `policy` (3.2); `prevent_destroy = true`. No `tags` argument: tags come from `default_tags` |
| `aws_kms_alias.core_banking` | `name = "alias/${var.kms_key_alias}"`, targets the key, `prevent_destroy = true` (without the alias, engineering loses access and the boundary's deny stops matching) |

Outputs: `kms_key_arn`, `kms_key_alias` (with the `alias/` prefix).

Teardown: none, the key is long-lived. `terraform destroy` in this root fails
on purpose, as in bootstrap.

### 3.2 Key policy: exactly two statements

| Sid | Principal | Actions | Condition |
|---|---|---|---|
| `AccountIamPolicies` | `AWS: arn:<partition>:iam::<account>:root` | `kms:*` | None (AWS's standard statement) |
| `CloudWatchLogs` | `Service: logs.<region>.amazonaws.com` | `kms:Encrypt`, `kms:Decrypt`, `kms:ReEncrypt*`, `kms:GenerateDataKey*`, `kms:Describe*` | `ArnLike kms:EncryptionContext:aws:logs:arn` = `arn:<partition>:logs:<region>:<account>:log-group:<prefix>*`, one value per prefix |

Both are `Allow` on resource `*`. The policy names no IAM role (D2). Later
cross-account statements are added in place, without replacing the key.

### 3.3 How each principal and service gets access

| Who | How it uses the key | Allowed by |
|---|---|---|
| Administrator, `OrganizationAccountAccessRole` | Directly | `AdministratorAccess` |
| Engineering role | Directly | FND-3 `KmsUse` |
| Secrets Manager | With the caller's own `GenerateDataKey` and `Decrypt` (`kms:ViaService`). No grant | FND-3 `KmsUse` |
| RDS | The caller needs `DescribeKey` and `CreateGrant`; RDS then works through the grant. An RDS-managed admin secret also takes the Secrets Manager path | FND-3 `KmsUse` and `KmsGrant` |
| DMS | Replication storage works like RDS. A role DMS uses to read a secret takes the Secrets Manager path, which the boundary allows | FND-3 `KmsUse` and `KmsGrant` |
| CloudWatch Logs | As its own service principal, not for the caller | Key policy `CloudWatchLogs` |

RDS, Secrets Manager and DMS need no service principal in the key policy. With
none there, they can act only for a principal this account has authorized.

### 3.4 Looking up the key from other roots (AC7, AC8)

```hcl
data "aws_kms_key" "core_banking" {
  key_id = "alias/abc-bank-kms-key"
}
# use data.aws_kms_key.core_banking.arn
```

This calls only `kms:DescribeKey`, so it works as engineering. Do **not** use
`data "aws_kms_alias"`: it calls `kms:ListAliases`, which engineering lacks.

The `key_lookup` fixture holds this block plus a `terraform_data` resource that
stores the ARN. The test runs it as engineering, with state key
`tests/abc-4/<run-id>/terraform.tfstate`: plan and apply succeed (AC7), then
destroy succeeds and the key is still `Enabled` (AC8). No real session root
exists until ABC-6.

### 3.5 Access checks (AC4 to AC4f)

A role can use the key in only three ways: its IAM policies (through
`AccountIamPolicies`), a key-policy statement, or a grant. Each gets its own check:

1. **Key policy:** read the live policy as administrator. Its Allow statements
   are exactly the two in 3.2, with those principals and conditions. This also
   covers AC5, and shows that no role gets access from the key policy.
2. **IAM policies and boundary:** `simulate-principal-policy` **without** a
   resource policy, which is what the simulator supports for roles.
3. **Grants:** `aws kms list-grants` is empty at delivery (recorded in the PR;
   not a repeatable test, because ABC-6 will add RDS grants).

Every simulation uses the real key ARN and the context
`kms:ResourceAliases = ["alias/abc-bank-kms-key"]` (type `stringList`). Without
it, FND-3's statements don't match and a denial means nothing.

| AC | Extra context | Expected | Control that shows the check works |
|---|---|---|---|
| AC4 | None | Engineering denied `ScheduleKeyDeletion`, `DisableKey`, `PutKeyPolicy`. Run twice: without the key policy, and with it as the AC says | Engineering allowed `kms:Encrypt`; administrator allowed the same three actions |
| AC4b | None | Administrator allowed `PutKeyPolicy`, `ScheduleKeyDeletion` | AC4 |
| AC4c | None | Over every role outside `/aws-service-role/`, the set allowed `kms:Decrypt` **equals** {Administrator, ABCBankEngineering, `OrganizationAccountAccessRole`} | The three expected allows. The AC4f role exists during the scan, so at least one other role is checked |
| AC4d | `kms:GrantIsForAWSResource` (boolean) | Engineering `CreateGrant`: `true` allowed, `false` denied | Each is the other's control |
| AC4f | No `kms:ViaService` | `/eng/` test role: `explicitDeny` on `kms:Decrypt` | Same call with `kms:ViaService = secretsmanager.us-east-1.amazonaws.com` is allowed, so the role's own policy works and the boundary is what denies |

If AC4's run **with** the key policy returns `allowed` or an error, that is the
simulator's limit, not a reason to change the key policy. Record the result and
escalate to the owner; do not drop the assertion silently.

Live checks as engineering: AC3; AC4a; AC4e, plus a log group
`/aws/rds/abc-4-test` that must succeed (the prefix ABC-6 uses). Test secrets,
log groups and roles carry the cost tags and are deleted in teardown.

### 3.6 Existing tests and the new roots

| Existing check | Effect |
|---|---|
| Backend, state key, version pins, cost tags, descriptions, no account IDs, no IAM users (TC04, TC11, TC28, TC38, TC43, TC45) | Run on every root. Foundation passes if it follows 3.1 |
| TC28 `default_tags` | Also covers fixtures that have an `aws` provider, so `key_lookup` needs `cost_tags` and `default_tags` |
| TC11 backend rules | `key_lookup` needs the partial backend without `key`, like `state_probe` |
| `make test` (`-lockfile=readonly`) | Fails for `key_lookup` without a committed lock file. `state_probe` has none because it uses no provider |
| TC41 (fmt), TC42 (validate, lock file committed) | **List only bootstrap and the fixtures.** They don't fail, but they don't cover foundation. Add it. `make test` and `make lint` already cover every root |
| `ProbeRoot`, `create_probe_role` in `aws_support.py` | Hard-coded to ABC-3's fixture, state prefix and S3 policy. Add parameters that default to today's values |

New offline tests: the 3.1 key settings; `prevent_destroy` on key and alias;
exactly one root declares the alias.

### 3.7 Cost

About $1 per month plus requests (first 20,000 per month free). AWS adds $1 per
month after each of the first two yearly rotations, so about $3 from year three.
Nothing is billed by the hour. The AWS tests cost under $0.01.

## 4. Data model

No data or schema changes. The key will protect personal data once the
customers table exists. No effect on CDC.

## 5. Risks

| Risk | Mitigation and detection |
|---|---|
| A new alias can take about 5 minutes to count in `kms:ResourceAliases`, so AC3 can fail right after apply | Tests retry for up to 5 minutes before failing |
| An ABC-5 edit removes the key from the shared root (`prevent_destroy` does not protect a deleted block) | The offline tests fail if the key or alias is missing. Deletion waits 30 days and can be cancelled |
| An administrator creates a role without the boundary that can decrypt | Not blocked (the story keeps the account statement). The AC4c scan reports it |
| RDS or DMS needs a key permission FND-3 did not grant (AWS's sample policies also list `ListGrants` and `RevokeGrant`) | Found when ABC-6 first applies; the fix is in FND-3. Its boundary has 47 characters left |

## 6. Open questions

Q1 to Q4 are the story review's questions.

| # | Question | Recommended assumption |
|---|---|---|
| Q1 | Must AC4 and AC4c also prove that the key policy gives no forbidden access? | Yes. The simulator alone can't show it for roles. Use the three checks in 3.5 |
| Q2 | Must AC7's lookup work as the engineering role, or should FND-3 add `kms:ListAliases`? | It must work as engineering, using `data "aws_kms_key"`. FND-3 is not reopened |
| Q3 | Must the alias be exactly `abc-bank-kms-key`? | Yes. With any other alias AC3, AC4a and AC4d fail, and the boundary's deny stops matching |
| Q4 | Is "(through grants)" a real restriction? | No. The rule is that the three services act only for a principal in the ABC Bank account, each by its own method (3.3) |
| Q5 | Should the key's own root refuse `terraform destroy`? (R4 covers only other roots) | Yes, as for the state bucket. Deleting the key takes a deliberate code change |
| Q6 | ABC-6 expects `terraform plan` in this root to show no changes, run as engineering. That role can't read the key's policy, tags or rotation | Run that check as administrator. Correct ABC-6 before it is built; nothing changes here |

## 8. Decision record

**D1 The key goes in the shared root `infra/foundation/`, not its own root.**

- *Shared root (chosen):* what AGENTS.md describes. The key and the network have
  the same lifecycle and the same operator (administrator), with one state, one
  lock file and one plan to check.
- *Own root (`infra/kms/`):* a network change could never touch the key, and the
  network could be destroyed alone. It costs a second root to maintain and
  departs from AGENTS.md.
- *Trade-off accepted:* ABC-5's plans include the key, and `terraform destroy`
  of the whole root always fails. To rebuild the network, change its code or use
  `-target`. `prevent_destroy` and the offline tests limit the risk. Splitting
  later only moves state; the key is not replaced.

**D2 The key policy names no IAM roles.** Identity Center role ARNs change when
a permission set is recreated, which would leave dead entries in the policy.
FND-3's IAM policies already give the exact access the story asks for. It also
makes the simulator's result meaningful, because all role access comes from IAM
policies. An explicit deny on key administration (as on the state bucket) was
considered and rejected: it adds a lockout risk and removes no access that
exists today.
