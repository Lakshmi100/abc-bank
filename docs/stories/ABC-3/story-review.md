# Story review: ABC-3 Terraform state storage for the ABC Bank account

Round 1 · 2026-12-02

## Gate

The orchestrator reads this block. Keep it valid JSON and keep the keys exactly.

```json
{
  "key": "ABC-3",
  "round": 1,
  "score": 83,
  "threshold": 80,
  "verdict": "READY",
  "blocking": [],
  "criteria": {"C1": 10, "C2": 16, "C3": 20, "C4": 12, "C5": 10, "C6": 5, "C7": 5, "C8": 5},
  "questions": 4
}
```

## Scores

| # | Criterion | Score | Max | Evidence (quoted from the story) | Gaps |
|---|-----------|-------|-----|----------------------------------|------|
| C1 | Intent and context | 10 | 10 | "As the engineer building ABC Bank's infrastructure, I want Terraform state for the ABC Bank account stored remotely, with locking, so that state survives between sessions and laptops, and two runs can't corrupt it." Source link to issue #3; roadmap quote "`docs/00-roadmap.md` §1" (confirmed: roadmap §1 line "Terraform for all infrastructure, with remote state in S3 and locking; one state bucket per account..."). | None. |
| C2 | Requirements | 16 | 20 | R1 "stored in S3 in the ABC Bank account, in `us-east-1`"; R2 "the second waits or fails with a lock error"; R3 "Earlier versions of each state file are kept"; R4 "`infra/bootstrap/` ... the bootstrap's own state is moved into it"; R5 "Destroying any other `abc-bank` Terraform root never removes it"; Encryption row "the AWS-managed S3 key is acceptable here". | (a) "AWS-managed S3 key" is ambiguous: it can mean SSE-S3 (S3-managed keys, AES256) or SSE-KMS with the AWS-managed KMS key `aws/s3`. These are different configurations, and AC6 ("shows encryption at rest enabled") cannot tell them apart. Every new S3 bucket has SSE-S3 by default, so AC6 as written cannot fail (-4). |
| C3 | Acceptance criteria | 20 | 25 | AC1 to AC9 cover every requirement and constraint: R1 by AC1/AC2, R2 by AC3, R3 by AC4, R4 by AC1/AC2a, R5 by AC8, TLS and public access by AC5, encryption by AC6, tags by AC7, access by AC7a, cost by AC8a, fmt/validate by AC9. | AC7a: "denied for any other role in the account apart from `OrganizationAccountAccessRole` and AWS service-linked roles" does not give a concrete input. The tester cannot list "any other role", and the roles that matter most are not named: roles the engineering role creates under the FND-3 permissions boundary. That boundary is capped to the engineering role's own permissions, which include reading and writing the state bucket, so those roles would be allowed unless the bucket policy denies them. Whether they must be denied, and which roles the test uses, are both undefined (-5). |
| C4 | Constraints | 12 | 15 | Constraints table covers every AGENTS.md item: personal data ("resource identifiers and connection details, not personal data"), PCI ("Not applicable"), network and access ("never public ... Requests that don't use TLS are refused"), encryption (AWS-managed key, with reason), cost ("Long-lived root ... under $0.50 per month"), tagging ("four cost tags"), downstream ("Not applicable"). | Secrets in state are not addressed. "Connection details" could include database passwords: ABC-6 (core-banking Postgres) stores its state here, and Terraform writes values such as an RDS master password to state in plain text. The story does not say whether state may hold secrets, or whether later roots must keep them out (-3). |
| C5 | Scope boundaries | 10 | 10 | Out of scope: "State storage for the management and Offers Platform accounts"; "Switching state encryption to the customer-managed key"; "CI access to state (GitHub Actions OIDC)". | None that matter. See Nice to know about the Makefile. |
| C6 | Dependencies and inputs | 5 | 10 | "FND-3 (Lakshmi100/aws-foundations#3): the ABC Bank account and the administrator and engineering roles." Confirmed: issue is CLOSED, titled "AWS organization, accounts and Identity Center access". ABC-4 (#4) is referenced, not a dependency (exists, open). | Implied dependency not listed: FND-3 already fixed the bucket name. Its decision of Nov 1, 2026 says "the ABC Bank state bucket is `abc-bank-offers-platform` ... S3 names are global, so ABC-3 confirms it when it creates the bucket", and the ABC Bank engineering role was granted read/write on that name only. The story never names the bucket. Another name would leave the engineering role without access, so AC7a would fail and every session root from ABC-6 on would be blocked. The story also does not say what happens if the name is taken (-5). |
| C7 | Free of design | 5 | 5 | "`infra/bootstrap/` ... because it has to exist before any other root can use it"; "bootstrap's own state is moved into it, so no state is kept only on a laptop"; "AWS-managed S3 key ... because CMK not yet available"; AC7 "any lock store if the design uses one" (the locking mechanism is left to the architect). | No unexplained design choices that cost points. See "Design detail to confirm". |
| C8 | Open questions resolved | 5 | 5 | "Open questions: None." | No TBDs or contradictions. The "Proposed default, for the approver to confirm: TLS-only access" line is treated as confirmed by the `approved` label (see Nice to know). |
| | **Total** | **83** | **100** | | |

## Blocking issues
| # | Issue | Where in the story |
|---|-------|--------------------|
| none | No blocking issues. B1: none. "Proposed default" is covered by the approval. B2: every AC is testable, though AC7a needs a concrete role set (C3). B3: FND-3 exists and is closed. B4: the AWS-managed key departs from AGENTS.md's encryption rule, but the story addresses the constraint with a reason and defers the CMK switch, so it is not a forbidden request. B5: no hourly-billed resources. B6: no customer, account, card or transaction data. | |

## Questions for the story owner
Ordered by points recovered, largest first.

| # | Resolves | Question | Why it matters |
|---|----------|----------|----------------|
| Q1 | C6 | Must the state bucket be named `abc-bank-offers-platform`, the name FND-3's ABC Bank engineering role is already scoped to? If that name is taken when ABC-3 creates the bucket, what should happen: stop and reopen FND-3 to change the grant, or something else? | The engineering role's S3 permissions name this bucket. If the architect picks a different name, AC7a fails and session roots (ABC-6 on) cannot use state. |
| Q2 | C3 | For AC7a, which roles must the test show as denied? In particular, must roles created by the engineering role under the FND-3 permissions boundary be denied state access by the bucket policy? (Their boundary is capped to the engineering role's permissions, which include this bucket.) | The answer decides whether the bucket policy needs an explicit deny, and gives the tester a concrete set of roles to check instead of "any other role". |
| Q3 | C2 | By "AWS-managed S3 key", do you mean SSE-S3 (S3-managed keys, `AES256`) or SSE-KMS with the AWS-managed KMS key `aws/s3`? Which value should AC6 expect from `get-bucket-encryption`? | The two are configured differently. AC6 as written passes on any new bucket, because SSE-S3 is the S3 default, so it tests nothing unless the expected algorithm is named. |
| Q4 | C4 | May Terraform state in this bucket hold secrets (for example an RDS master password from ABC-6)? Or must later roots keep secrets out of state, for example with RDS-managed passwords in Secrets Manager? | If secrets may land in state, the access rules and the decision to delay the customer-managed key carry more weight. Later stories (ABC-6) also need to know the rule. |

## Nice to know

- **TLS proposed default:** the "Decisions" section still says "Proposed default, for the approver to confirm: TLS-only access to the state bucket". The `approved` label is taken as confirmation; it is also stated as a firm constraint and tested by AC5. Consider updating the line to "confirmed".
- **R2 vs AC3:** R2 allows "waits or fails with a lock error", while AC3 expects a failure. With Terraform's default `-lock-timeout=0` a second run fails, so AC3 is consistent. Just noting that AC3 is the narrower expectation.
- **Version retention:** R3 is read as "keep every earlier version indefinitely" (no noncurrent-version expiry). If you want old versions expired after some time, say so.
- **Deleting versions:** the story does not say whether the engineering role's "write" access includes deleting object versions (`s3:DeleteObjectVersion`). That would let it remove the history R3 relies on. The architect will decide unless you want it fixed.
- **Restore procedure:** R3's purpose is "so a damaged state can be restored", but no AC asks for documented restore steps in `infra/README.md`.
- **AC1 "empty ABC Bank account":** after FND-3 the account is not empty (roles, permissions boundary). This is read as "an account without the state storage". Which role runs the bootstrap (the administrator, per FND-3) is not stated but follows from FND-3.
- **Which role runs AC2, AC3 and AC8:** running them as the engineering role would also exercise its real access, beyond the simulator in AC7a.
- **Makefile:** this is the first story to add code to the repo. AGENTS.md requires that story to add a `Makefile` with `make test` and `make lint`. The story does not mention it, but AGENTS.md decides it.
- **CMK follow-up:** the switch to the customer-managed key is "a later change once ABC-4 (#4) exists", but no issue tracks it yet.

## Design detail to confirm

- **`infra/bootstrap/` as its own root:** kept as a constraint; the reason is stated ("has to exist before any other root can use it"), and it matches AGENTS.md's Terraform roots table.
- **Bootstrap state moved into the bucket:** kept; the reason is stated ("so no state is kept only on a laptop").
- **AWS-managed key instead of the CMK:** kept; the reason is stated (ABC-4's key does not exist yet). See Q3 for which kind.
- **`infra/README.md` as the documentation location:** no reason given. This is a documentation deliverable rather than a design choice, so no points deducted. Confirm it is where you want the bootstrap and backend instructions.
- **"Throwaway test root" (AC2, AC8) and `aws iam simulate-principal-policy` (AC7a):** these are test methods, not product design. Keep them if you want the tester bound to them; otherwise the tester may choose.
- **Locking mechanism:** correctly left to the architect ("any lock store if the design uses one").

## Earlier questions

None (round 1).
