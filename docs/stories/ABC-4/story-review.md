# Story review: ABC-4 Customer-managed KMS key for ABC Bank data

Round 1 · 2026-12-03

## Gate

The orchestrator reads this block. Keep it valid JSON and keep the keys exactly.

```json
{
  "key": "ABC-4",
  "round": 1,
  "score": 84,
  "threshold": 80,
  "verdict": "READY",
  "blocking": [],
  "criteria": {"C1": 10, "C2": 16, "C3": 15, "C4": 15, "C5": 10, "C6": 10, "C7": 3, "C8": 5},
  "questions": 4
}
```

## Scores

| # | Criterion | Score | Max | Evidence (quoted from the story) | Gaps |
|---|-----------|-------|-----|----------------------------------|------|
| C1 | Intent and context | 10 | 10 | "As the ABC Bank data owner, I want the bank's data encrypted with a key the bank controls, so that the bank decides who can read its data, and can show an auditor who used the key." The roadmap §1 quote and `01-business-problem.md` §8 (vendor risk, evidence of encryption) were both confirmed. | None. |
| C2 | Requirements | 16 | 20 | R1 "in `us-east-1`, with an alias that names its purpose. It protects **core-banking data**"; R2 "Automatic yearly key rotation is on"; R3 rights per principal; log group prefixes "`/aws/rds/` ... or `/abc-bank/core-banking/`, and no others"; "30 days"; R4; R5. | **The alias has no value (-4).** FND-3 fixed it as `abc-bank-kms-key`. The delivered engineering role can use a key only if it has that alias (`aws-foundations/organization/policies.tf`, `KmsUse` and `KmsGrant`, condition `kms:ResourceAliases`), and the boundary's deny (`DenyDirectKmsUse`) matches the same alias. "Names its purpose" for a core-banking-only key points to a different name. |
| C3 | Acceptance criteria | 15 | 25 | AC1 to AC9 cover every requirement: R1 by AC1, R2 by AC2, R3 by AC3 to AC5 and AC8a, R4 by AC8, R5 by AC7, plus tags (AC6), cost (AC8b) and fmt/validate (AC9). | (a) **AC4 and AC4c can pass when the key policy is wrong (-5, one cause).** AC4c's method does not include the key policy at all, so a key-policy statement that gives another role `kms:Decrypt` would not show. AC4 includes it, but the AWS CLI reference for `simulate-principal-policy` says "Simulation of resource-based policies isn't supported for IAM roles". ABC-3's live tests did see bucket-policy denies for roles, but never tested an Allow that names a role. (b) **AC7 does not say which role plans (-5).** The result depends on it: the engineering role, which runs session roots, has `kms:DescribeKey` but not `kms:ListAliases`. A lookup that lists aliases works as administrator and fails as engineering. |
| C4 | Constraints | 15 | 15 | The table covers every AGENTS.md item: personal data ("its policy is the access boundary for that data"), PCI, network and access, encryption, cost ("about $1 per month"), tagging, downstream ("extendable without replacing the key"). | None that matter. |
| C5 | Scope boundaries | 10 | 10 | Out of scope: Offers Platform keys, "Cross-account key grants for DMS", "Switching Terraform state encryption to this key". R1: "Other ABC Bank data (for example `exchange/` files) gets its own key in a later story." | None. |
| C6 | Dependencies and inputs | 10 | 10 | FND-3, ABC-3 and FND-4 are listed. All three issues are CLOSED. Confirmed in code: the engineering role and `EngineeringPermissionsBoundary` (`organization/policies.tf`), the state bucket (`infra/bootstrap/`), and an organization trail that records all management events with none excluded (`guardrails/cloudtrail.tf`). | None. The alias FND-3 fixed is scored once, under C2. |
| C7 | Free of design | 3 | 5 | The account statement is kept "so the key can't become unmanageable"; lookup by alias is "without hard-coding its ID or ARN"; AC5 allows "(or equivalent)". | R3 says RDS, Secrets Manager and DMS use the key "(through grants)", with no reason (-2). Secrets Manager does not work that way: it uses the caller's own `kms:GenerateDataKey` and `kms:Decrypt` permissions. A grants-only key policy would make AC4a fail. |
| C8 | Open questions resolved | 5 | 5 | "Open questions: None." | None. The "Proposed defaults, for the approver to confirm" are treated as confirmed by the `approved` label, as in ABC-3. |
| | **Total** | **84** | **100** | | |

## Blocking issues
| # | Issue | Where in the story |
|---|-------|--------------------|
| none | B1: no TBD or contradiction inside the story. B2: every criterion can be run; AC4 and AC4c can be run but may not prove their claim (C3, Q1). B3: all dependencies exist. B4: nothing forbidden. B5: a KMS key is billed monthly, not hourly. B6: no customer, account, card or transaction data is added or changed. | |

## Questions for the story owner
Ordered by points recovered, largest first.

| # | Resolves | Question | Why it matters |
|---|----------|----------|----------------|
| Q1 | C3 (5) | For AC4 and AC4c, must the test also prove that the key policy itself gives no forbidden access, for example by reading the live policy's statements? Or is the policy simulator result enough? | The simulator may not see a key-policy Allow that names a role. The key could then be open to another role, or deletable by engineering, while both criteria pass. |
| Q2 | C3 (5) | Must AC7's lookup by alias work for the **engineering** role with the permissions FND-3 already gives it (`kms:DescribeKey`, no `kms:ListAliases`)? Or should FND-3 be reopened to add `kms:ListAliases`? | ABC-6 looks the key up as the engineering role. If AC7 runs only as administrator, it can pass while ABC-6 fails. Reopening FND-3 is not free: the ABC Bank boundary has 47 characters left. |
| Q3 | C2 (4) | Must the alias be exactly `abc-bank-kms-key`, the name FND-3's engineering role and permissions boundary already depend on? | With any other alias, the engineering role cannot use the key through its IAM policy (AC3, AC4a, AC4d), and the boundary's explicit deny no longer matches it. |
| Q4 | C7 (2) | Is "(through grants)" a real restriction? Or is the rule only that RDS, Secrets Manager and DMS may use the key when acting for a principal in the ABC Bank account, by whichever method each service uses? | Read literally, it rules out the way Secrets Manager uses a key, so AC4a and ABC-6's admin secret would fail. |

## Nice to know

- **Who runs each check:** the engineering role cannot call `kms:GetKeyRotationStatus`, `kms:GetKeyPolicy` or the policy simulator. AC2, AC5 and all simulator checks therefore run as administrator.
- **ABC-6 AC8 is affected:** it expects `terraform plan` in this story's root to show no changes, and ABC-6 says the engineering role runs every criterion. That role cannot read the key's policy, rotation status, tags or aliases, so the plan would fail. Worth fixing in ABC-6: run that check as administrator.
- **Simulator context:** FND-3's grants and denies depend on `kms:ResourceAliases`. AC4d and AC4f need that context value or the results mean little.
- **AC4f test role:** FND-3 lets engineering create roles only under `/eng/` (apart from two DMS role names).
- **AC4e:** it tests the `/abc-bank/core-banking/` prefix, not `/aws/rds/`, which is the one ABC-6's exported logs use.
- **AC7 and AC8:** no session root exists yet. ABC-3's throwaway test root (`infra/tests/fixtures/state_probe/`) is a precedent.
- **Destroying the key's own root:** R4 covers only "any other" root. Whether the key's own root refuses `terraform destroy`, as ABC-3's bucket does, is left to the design.
- **30-day wait:** AC8a checks the Terraform setting. An administrator deleting the key outside Terraform could still choose as little as 7 days.
- **Cost over time:** AWS adds $1 per month after each of the first two rotations, so the key reaches about $3 per month after two years.
- **Audit record:** FND-4 is now done, so key use will be in the trail. No criterion checks for a KMS event there.
- **EC2 volumes:** R1's list does not include EBS. If ABC-6's access path uses an EC2 instance, ABC-6 must say which key encrypts its volume.
- **The later `exchange/` key:** FND-3's permissions cover only one alias, so a second key will need an FND-3 change.

## Design detail to confirm

- **"(through grants)" (R3):** no reason given. See Q4.
- **AWS's standard account statement (R3):** reason given. Keep.
- **`kms:GrantIsForAWSResource` (AC4d):** matches FND-3's delivered policy. Keep.
- **Symmetric key (AC1):** CloudWatch Logs supports only symmetric keys, so this is a real constraint. Keep, and add the reason.
- **Policy simulator as the test method (AC4, AC4b to AC4d, AC4f):** reason given for AC4 ("never tested by calling them for real"). Keep it for denials; see Q1 for what it may miss.

## Earlier questions

None (round 1).
