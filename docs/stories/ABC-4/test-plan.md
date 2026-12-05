# Test plan: ABC-4 Customer-managed KMS key for ABC Bank data

Written from the story only, independently of the design. `story-review.md` was
also read; it shaped Q1 to Q4 and the simulator context below. Where it says
how FND-3 was delivered, this plan treats that as unconfirmed.

## How these tests run

Framework and location: pytest in `infra/tests/`, next to the ABC-3 tests. ABC-3
also uses TC numbers, so ABC-4 tests go in their own files.

**Runs** column:

| Value | Meaning |
|---|---|
| offline | No credentials. Part of `make test` and `make lint`. |
| real AWS | Marked `aws`, so skipped unless `ABC_RUN_AWS_TESTS=1`. Read-only unless the case says "creates". |
| simulator | Marked `aws`. Calls only the IAM policy simulator and read-only lookups. |
| manual | Checked by the reviewer against the PR. Recorded as a skipped test, as in `test_manual_checks.py`. |

**Roles:** "admin" is `fnd-abc-bank-admin`; "engineering" is `fnd-abc-bank-engineering`.
The simulator and key-policy reads run as admin. `<alias>` is the alias the key
is given; tests look the key up by it and never hard-code an ID or ARN.

**Safety rules for every case:**

- No test calls `ScheduleKeyDeletion`, `DisableKey`, `PutKeyPolicy`, `DeleteAlias`
  or any other call that changes the key, its policy or its alias, as any role.
  A call expected to be denied is still not made.
- No test runs `terraform apply` or `terraform destroy` in the key's own root.
- Anything a test creates (secret, log group, role, probe root and its state) has
  the four cost tags where AWS supports them, and is removed by fixture teardown
  even if the test fails. None of it is billed by the hour.

**Simulator rules:** pass the live key policy as the resource policy, and
`aws:PrincipalArn` and `kms:ResourceAliases` = `<alias>` as context. The simulator
may ignore a key-policy `Allow` that names a role (Q1), so TC12, TC18 and TC19 read
the live key policy as a second, independent check.

## Cases

| ID | Covers (AC #) | Type | Runs | Scenario | Expected result |
|----|---------------|------|------|----------|-----------------|
| TC01 | AC1 | positive | real AWS | As admin, `describe-key` on `<alias>`. | `KeyManager` `CUSTOMER`, `KeyState` `Enabled`, `KeySpec` `SYMMETRIC_DEFAULT`, `KeyUsage` `ENCRYPT_DECRYPT`. The ARN is in `us-east-1` and in the account `get-caller-identity` returns. |
| TC02 | AC2 | positive | real AWS | As admin, `get-key-rotation-status` on the key. | `KeyRotationEnabled` is `true` and `RotationPeriodInDays` is 365. |
| TC03 | AC3 | positive | real AWS | As engineering, encrypt a test string with `<alias>`, then decrypt the result. | Both succeed, the decrypted text equals the original, and the `KeyId` returned is this key. |
| TC04 | AC3, R3 | positive | real AWS | As engineering, `describe-key`, `generate-data-key`, and `re-encrypt` from this key to this key. | All succeed. |
| TC05 | AC4 | negative | simulator | Engineering role: `kms:ScheduleKeyDeletion`, `kms:DisableKey`, `kms:PutKeyPolicy` on the key. | Each is `implicitDeny` or `explicitDeny`. |
| TC06 | AC4, R3 | negative | simulator | Engineering role: the other calls that change the key (`kms:DisableKeyRotation`, `kms:UpdateAlias`, `kms:DeleteAlias`, `kms:TagResource`, `kms:UntagResource`, `kms:RevokeGrant`). | Each is denied, because R3 does not list it for engineering (Q5). |
| TC07 | AC4 | boundary | simulator | Control: in the same test run and with the same inputs as TC05, simulate `kms:Encrypt` and `kms:Decrypt` for the engineering role. | Both `allowed`. This shows TC05's denials are not caused by a wrong ARN or missing context. |
| TC08 | AC4a | positive | real AWS (creates a secret) | As engineering, create a uniquely named secret encrypted with the key, read its value, then delete it with no recovery window. | All three succeed. `describe-secret` shows this key before deletion and "not found" after it. |
| TC09 | AC4b | positive | real AWS | As admin, `get-key-policy`. | Succeeds and returns valid JSON. |
| TC10 | AC4b | positive | simulator | Administrator role: `kms:PutKeyPolicy`, `kms:ScheduleKeyDeletion`, and `kms:DisableKey` (R3). | All `allowed`. |
| TC11 | AC4c | negative | simulator | List every IAM role. Leave out the administrator role, the engineering role, `OrganizationAccountAccessRole` and roles under `/aws-service-role/`. Simulate `kms:Decrypt` on the key for each remaining role. | None is `allowed`. The test prints the roles checked and fails if a page of roles was skipped. |
| TC12 | AC4, AC4c, R3 | negative | real AWS | As admin, read the live key policy and every grant on the key. | No `Allow` gives `kms:Decrypt` (or `kms:*`) to an IAM role or user outside the R3 exceptions. No `Allow` naming the engineering role includes `kms:*`, `kms:Put*`, `kms:Disable*` or `kms:Schedule*`. No `Allow` uses `NotPrincipal` or `NotAction`. No grant's grantee is an IAM role or user outside the exceptions. |
| TC13 | AC4c, R3 | positive | simulator | `OrganizationAccountAccessRole`: `kms:PutKeyPolicy` and `kms:Decrypt`. | Both `allowed`: the break-glass path works. |
| TC14 | AC4d | positive | simulator | Engineering role: `kms:CreateGrant` with `kms:GrantIsForAWSResource` = `true`. | `allowed`. |
| TC15 | AC4d | negative | simulator | Same with `kms:GrantIsForAWSResource` = `false`. | Denied. |
| TC16 | AC4d | boundary | simulator | Same with `kms:GrantIsForAWSResource` left out. | Denied: a missing value does not count as true. |
| TC17 | AC5 | negative | real AWS | Read the live key policy. Check each `Allow` whose principal is `"*"` or contains `"AWS": "*"`, alone or in a list. | Each has a condition that requires the ABC Bank account ID (`aws:PrincipalAccount`, `kms:CallerAccount` or equivalent), with an operator that also fails when the value is missing (no `...IfExists`). |
| TC18 | AC5, R3 | negative | real AWS | Read every principal in the live key policy. | No principal belongs to another account. Access for RDS, Secrets Manager and DMS is limited to callers in the ABC Bank account. |
| TC19 | R3 | positive | real AWS | Read the live key policy for AWS's standard account statement. | An `Allow` of `kms:*` to the ABC Bank account root exists. |
| TC20 | AC4e | positive | real AWS (creates a log group) | As engineering, create log group `/abc-bank/core-banking/test` with the key, then delete it. | Creation succeeds, `describe-log-groups` shows this key, and the group is gone after deletion. |
| TC21 | AC4e | negative | real AWS (may create a log group) | As engineering, create `/other/test` with the key. | Fails, and the group does not exist afterwards. If it was created, teardown deletes it and the test fails. |
| TC22 | AC4e | boundary | real AWS (may create a log group) | Repeat TC21 as admin, who is allowed to create any log group. | Fails with an error about the KMS key, not `AccessDenied` on `logs:CreateLogGroup`. This proves the key policy causes the refusal. |
| TC23 | AC4e, R3 | positive | real AWS (creates a log group) | As admin, create `/aws/rds/abc-4-test` with the key, then delete it. | Succeeds: the prefix RDS log exports need also works. |
| TC24 | AC4e, R3 | boundary | real AWS (may create log groups) | As admin, create near-miss names with the key: `/abc-bank/core-banking-test`, `/aws/rds-test`, `/test/aws/rds/x`. | All fail with an error about the KMS key. |
| TC25 | AC4f | negative | simulator (creates a role) | As engineering, create a test role with FND-3's permissions boundary and its own policy allowing `kms:Decrypt` on the key. Simulate `kms:Decrypt` for it. Teardown deletes the role. | Denied, and the result's `PermissionsBoundaryDecisionDetail` shows the boundary does not allow it. |
| TC26 | AC4f | boundary | simulator | Control: `simulate-custom-policy` with the same role policy and no boundary. No role is created. | `allowed`, so the denial in TC25 comes from the boundary. |
| TC27 | AC6 | positive | real AWS | As admin, `list-resource-tags` on the key. | Includes `data-product=abc-bank`, `environment=dev`, `owner=Lakshmi100`, `cost-center=offers-platform-portfolio`, matching case exactly. |
| TC28 | AC7, R5 | positive | real AWS (creates probe state) | As engineering, plan and apply a throwaway probe root that looks the key up by `<alias>` and outputs its ARN. The root manages only a `terraform_data` resource. | Both exit 0, and the ARN equals the one in TC01 (Q2). |
| TC29 | AC7 | positive | real AWS | Same plan as admin. | Exits 0 with the same ARN. |
| TC30 | AC7 | negative | real AWS | Plan the probe root with an alias that does not exist. | Plan fails with an error naming the alias, so a wrong alias cannot pass unnoticed. |
| TC31 | AC7, R5 | negative | offline | Scan all Terraform under `infra/`. | No hard-coded KMS key ID or key ARN. |
| TC32 | AC8, R4 | positive | real AWS (destroys only the probe root) | Run `plan -destroy` on TC28's probe root and save it. Stop unless it deletes only the `terraform_data` resource. Then apply that saved plan. | Destroy exits 0. `describe-key` still shows `Enabled` with no `DeletionDate`, and `<alias>` still points to the same key. |
| TC33 | AC8, R4 | regression | offline | Scan every root under `infra/`. | Exactly one root declares the key and its alias. It is a long-lived root, not a session root or a test fixture. |
| TC34 | AC8a | positive | offline | Read the key's deletion window in Terraform, resolving a variable default if one is used. | Exactly 30. It is set explicitly, not left to the provider default. |
| TC35 | AC8b | positive | manual | Reviewer reads the PR description. | It states about $1 a month plus requests. |
| TC36 | AC9 | positive | offline | `terraform fmt -check -recursive`, and `init -backend=false` plus `validate` in every root, including the new one. | All exit 0. |
| TC37 | AGENTS.md (long-lived roots) | regression | real AWS | As admin, `terraform plan -detailed-exitcode` in the key's root after it is applied. | Exit 0: no changes. |
| TC38 | Downstream constraint | boundary | manual | Reviewer copies the key's root to a temp folder, adds one statement to the key policy, and runs `plan` as admin. The plan is never applied. | The plan updates the key in place. It does not replace or delete it. |
| TC39 | – (ABC-3) | regression | offline | Run all of ABC-3's offline tests with the new root and fixtures present. | All pass without being edited or weakened: backend settings, one state key per root, version pins, cost tags, documented variables and outputs, no account IDs. |
| TC40 | – (ABC-3) | regression | offline | Run `make test` and `make lint` with no AWS credentials and `ABC_RUN_AWS_TESTS` unset. | Both exit 0, `make test` validates the new root, and every ABC-4 `aws` test is skipped. |
| TC41 | – (ABC-3), out of scope | regression | real AWS | As admin, read the state bucket's encryption and the encryption of the bootstrap and new root state objects. | All still `AES256`: state was not switched to the new key. |
| TC42 | – (ABC-3) | regression | real AWS | As admin, `terraform plan -detailed-exitcode` in `infra/bootstrap/`. | Exit 0: the state bucket and its policy are unchanged. |
| TC43 | – (ABC-3) | regression | real AWS | Run ABC-3's `aws` tests together with ABC-4's (`make test-aws`). | All pass. State access by role is unchanged, and the two sets of test roles and probe state do not interfere. |
| TC44 | AC4a, AC4e, AC4f, AC8 | regression | real AWS (cleanup) | After teardown, look for everything the ABC-4 tests created. | No test secret, log group, role, or probe state (all versions and locks) is left. State outside the probe's own prefix is untouched. |

Types: positive, negative, boundary, regression.

## Acceptance criteria coverage

| AC # | Criterion | Cases |
|------|-----------|-------|
| AC1 | Customer-managed, enabled, symmetric key in `us-east-1` | TC01 |
| AC2 | Rotation is on | TC02 |
| AC3 | Engineering can encrypt and decrypt | TC03, TC04 |
| AC4 | Engineering cannot delete or disable the key or change its policy | TC05, TC06, TC07, TC12 |
| AC4a | Engineering can create and delete a secret encrypted with the key | TC08, TC44 |
| AC4b | Administrator can read and change the policy and schedule deletion | TC09, TC10 |
| AC4c | No other role can decrypt | TC11, TC12, TC13 |
| AC4d | Grants only for AWS resources | TC14, TC15, TC16 |
| AC4e | Log groups: allowed prefix works, others fail | TC20, TC21, TC22, TC23, TC24, TC44 |
| AC4f | The permissions boundary denies decrypt | TC25, TC26, TC44 |
| AC5 | No open `*` principal | TC17, TC18 |
| AC6 | Four cost tags | TC27 |
| AC7 | Lookup by alias plans without errors | TC28, TC29, TC30, TC31 |
| AC8 | Destroying a session root leaves the key enabled | TC32, TC33, TC44 |
| AC8a | 30-day deletion window in Terraform | TC34 |
| AC8b | PR states the monthly cost | TC35 |
| AC9 | `fmt -check` and `validate` pass | TC36 |

## Questions for the story

Each question gives the assumption the plan uses until it is answered.

1. **Is the simulator enough proof for AC4 and AC4c?** It may ignore a key-policy `Allow` that names a role, so both could pass while the key is open. Assumed: no, so TC12 also reads the live policy and grants.
2. **Which role must AC7's lookup work for?** Session roots run as engineering, and the story review says that role lacks `kms:ListAliases`. Assumed: engineering (TC28) and admin (TC29) must both work.
3. **What exactly is the alias?** The story says only that it "names its purpose"; the story review says FND-3's permissions depend on `abc-bank-kms-key`. Assumed: the design names it, and TC03, TC08 and TC25 fail if it does not match FND-3.
4. **Is "(through grants)" in R3 a strict rule?** The story review says Secrets Manager uses the caller's own permissions, not grants. Assumed: no. TC18 checks only that callers are in the ABC Bank account.
5. **Is R3's list of engineering rights complete?** It names three forbidden actions but not, for example, turning off rotation or deleting the alias. Assumed: complete, so TC06 expects those to be denied.
6. **Should `terraform destroy` in the key's own root be blocked?** R4 covers only other roots. Assumed: not required, so no case checks it.
7. **May engineering create the test resources with cost tags?** AC4a, AC4e and AC4f need it to create a secret, a log group and a role, and the story gives no allowed names for the secret or role. Assumed: yes, under names FND-3 permits. A refusal is reported as a finding, not worked around by using admin.
8. **What is "a session root" in AC8?** None exists yet. Assumed: a throwaway probe root that looks the key up is acceptable evidence.
