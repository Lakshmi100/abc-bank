# Story review: ABC-5 Private network for the ABC Bank account

Round 2 · 2026-12-10

## Gate

The orchestrator reads this block. Keep it valid JSON and keep the keys exactly.

```json
{
  "key": "ABC-5",
  "round": 2,
  "score": 100,
  "threshold": 80,
  "verdict": "READY",
  "blocking": [],
  "criteria": {"C1": 10, "C2": 20, "C3": 25, "C4": 15, "C5": 10, "C6": 10, "C7": 5, "C8": 5},
  "questions": 0
}
```

The owner's answers settle all three round 1 questions and the B2 blocking issue. `docs/stories/ABC-5/story.md` matches the current body of issue #5, which still has the `approved` label (checked with `gh issue view 5`).

## Scores

| # | Criterion | Score | Max | Evidence (quoted from the story) | Gaps |
|---|-----------|-------|-----|----------------------------------|------|
| C1 | Intent and context | 10 | 10 | "As the engineer building ABC Bank's systems, I want a private network in the ABC Bank account that RDS and DMS can run in, so that the core-banking database and change data capture never need to be on the internet." The Context section quotes roadmap §4 Phase 1 and §6, and names ABC-6 (#6) and a later DMS story as the users. | None. Same as round 1. |
| C2 | Requirements | 20 | 20 | R2 now says: "only S3 buckets that belong to this AWS organization, plus the AWS-owned buckets in `us-east-1` that AWS documents for **Amazon Linux 2023** package repositories and for **SSM Agent**. The design names each bucket and cites the AWS documentation page it comes from, so nothing is guessed. Amazon Linux 2 repositories are not included". R1, R3, R3a ("no rules"), R3b ("at least 200 free IP addresses"), R3c, R4 and R5 are unchanged from round 1 and were already concrete. | None. The scope of the AWS-owned list is now fixed: AL2023 only (AL2 is excluded) and SSM Agent only (not the wider Systems Manager feature buckets). The source is fixed too: AWS documentation for `us-east-1`. The story leaves the actual names to the design, with a citation for each, which is enough. See "Nice to know" 1 for one point the architect should state. |
| C3 | Acceptance criteria | 25 | 25 | Each requirement maps to a criterion: R1→AC1, AC4; R2→AC3; R3→AC2, AC3a, AC4; R3a→AC3b; R3b→AC3c; R3c→AC3d; R4→AC7; R5→AC6, AC8, AC8a; ABC-4 dependency→AC8b; tagging→AC5; lint→AC9. AC3 now reads "its endpoint policy allows only buckets whose `aws:ResourceOrgID` is this organization's, plus exactly the AWS-owned buckets the design names for requirement 2 (Amazon Linux 2023 repositories and SSM Agent, each with its AWS documentation source)." AC7 now reads "plans without errors when run as the **ABCBankEngineering** role, as ABC-6 (#6) will." | None. **AC3 is testable.** The tester gets a fixed list from the design and checks three things. (a) The policy's AWS-owned statements match that list exactly, with nothing extra and nothing missing. (b) Every other access depends on `aws:ResourceOrgID`. (c) Each listed bucket has a cited AWS page that names it for AL2023 repositories or SSM Agent in `us-east-1`, and none of them is an AL2 repository. Each check passes or fails. The tester doesn't need to invent a list, and the story limits what the design may put on it. **AC7** names the role, so a pass as Administrator no longer counts. **AC8b** gives concrete checks: same key ARN, `Enabled`, the alias points at the key, and `terraform plan` shows no changes as Administrator. |
| C4 | Constraints | 15 | 15 | Same constraints table as round 1, which covers every AGENTS.md item: personal data and PCI ("Not applicable: no data"), network and access ("No NAT gateway, no internet gateway route from private subnets, no public subnets"), encryption ("Not applicable"), cost ("Persistent and free of hourly charges", AC6, AC8a), tagging (AC5), and downstream ("leave room for DMS ... and for the engineer access path in ABC-6 (#6)"). | None. |
| C5 | Scope boundaries | 10 | 10 | Out of scope: interface endpoints and anything billed by the hour, the ABC-6 access path, other accounts' networking, VPC flow logs, a DynamoDB gateway endpoint, and default VPCs in other regions. R2 adds "Amazon Linux 2 repositories are not included". | None. |
| C6 | Dependencies and inputs | 10 | 10 | "FND-3 (Lakshmi100/aws-foundations#3): the ABC Bank account and the administrator and engineering roles." "ABC-3 (#3): Terraform state storage." "ABC-4 (#4): the KMS key and alias in `infra/foundation/`, which this network shares (ABC-4's design decision D1)." | None. All three are confirmed. FND-3: the `Administrator` and `ABCBankEngineering` permission sets, with `Ec2Read` (`ec2:Describe*`, `ec2:Get*`) at `aws-foundations/organization/policies.tf:315`. ABC-3: `infra/bootstrap/`. ABC-4: `infra/foundation/kms.tf` (`aws_kms_alias.core_banking`, name `alias/${var.kms_key_alias}`), and `variables.tf` sets the default to `abc-bank-kms-key`, which matches AC8b. |
| C7 | Free of design | 5 | 5 | The S3 gateway endpoint, no NAT gateway, at least 200 free IPs, deleting the default VPC and the `aws:ResourceOrgID` condition are the same as round 1, and each has a reason. R2's "the design names each bucket and cites the AWS documentation page" leaves the choice of names to the architect and limits it to what AWS documents. | None that cost points. |
| C8 | Open questions resolved | 5 | 5 | "Open questions: None." Decisions dated Dec 10, 2026 record the answers to Q1–Q3. | No TBDs or contradictions. The "Proposed defaults" line is older wording; see "Nice to know" 2. |
| | **Total** | **100** | **100** | | |

## Blocking issues
| # | Issue | Where in the story |
|---|-------|--------------------|

None.

- B1: no open questions, TBDs or contradictions.
- B2: cleared. AC3 now checks the policy against a list the design must give, with sources the story defines. Every other criterion can be tested as written.
- B3: FND-3, ABC-3 and ABC-4 exist and are delivered.
- B4: nothing forbidden. The story keeps "no NAT gateway".
- B5: no hourly-billed resources (R5, AC6).
- B6: no customer, account, card or transaction data is added or changed.

## Questions for the story owner
Ordered by points recovered, largest first.

| # | Resolves | Question | Why it matters |
|---|----------|----------|----------------|

None.

## Nice to know
Points that would not change the design, the tests or the delivery. No
points deducted; not counted in "questions".

1. **The SSM Agent documentation page lists more than agent buckets.** The AWS page on SSM Agent's communication with AWS-managed S3 buckets lists buckets for agent install and update. It also lists buckets for patching (for example patch baseline snapshots) and other documents, under the same "required" heading. R2 limits the list to "SSM Agent", and the round 1 question set that apart from the wider Systems Manager features. The architect should therefore say which entries on the cited page the design takes and why, so that AC3's "exactly" check has no grey area.
2. **Older wording in Decisions.** "Proposed defaults, for the approver to confirm: S3 endpoint limited to the organization's buckets plus the AWS-owned package and Systems Manager buckets" is broader than the Dec 10 decision and R2 (AL2023 and SSM Agent only). The reviewer reads the dated Dec 10 decision, R2 and AC3, which agree, as the rule. The owner may want to remove or reword the older line.
3. **R3's last sentence still doesn't match FND-3.** "No technical control prevents one being attached later." Under FND-3, `ABCBankEngineering` cannot create or attach an internet gateway; only Administrator can. This doesn't change the design or the tests.
4. **Carried over from round 1, still true:**
   - Only Administrator can create the VPC and delete the default VPC, because the FND-3 engineering role has no VPC, subnet or route actions.
   - Engineering can later add rules to the default security group or change the S3 endpoint policy. The story only requires the state at delivery.
   - No IPv6 is assumed. An egress-only internet gateway is not checked.
   - AC5 should state which AWS-created defaults count as created by the story: the main route table, the default NACL and the default security group.
   - AC8 needs a fixture session root, like ABC-4's `infra/tests/fixtures/key_lookup`.
   - AC3 inspects the policy text; it does not run a behavioural test from an instance.
   - The header still says "Draft ID: FND-4" and "Readiness: 96/100" from the draft.
5. **AC7 and state access.** If AC7's lookup root uses the S3 backend, the engineering role also needs access to the state bucket. A fixture with local state avoids that question. ABC-4's fixture is the pattern to follow.

## Design detail to confirm
Design choices found in the story. For each, keep it as a constraint (and add
the reason to the story) or remove it and leave it to the architect.

These are unchanged from round 1, and each has a reason: the S3 gateway endpoint instead of a NAT gateway, `aws:ResourceOrgID` in AC3, deleting the default VPC, and at least 200 free IPs per subnet. R2's new rule that the design names and cites each AWS-owned bucket is a delivery requirement for the design, not a design choice. No action needed.

## Earlier questions
Round 1 (`docs/stories/ABC-5/story-review.round1.md`: score 81, NEEDS_INFO, blocking B2, 3 questions).

| Round 1 item | Status | Where answered |
|--------------|--------|----------------|
| B2: AC3 can't be tested, because R2 names no buckets | **Answered** | R2 limits the list to AL2023 repositories and SSM Agent in `us-east-1`, excludes AL2, and makes the design name each bucket with its AWS documentation source. AC3 checks "exactly" that list. Decision dated Dec 10 (Q1). |
| Q1 (B2, C3, C2; 9 points): which AWS-owned buckets, and is AL2 included | **Answered** | Same as B2. C2 rises from 16 to 20 and C3 recovers 5 points. |
| Q2 (C3; 5 points): which role AC7 runs as | **Answered** | AC7: "when run as the **ABCBankEngineering** role, as ABC-6 (#6) will." Decision dated Dec 10 (Q2). |
| Q3 (C6; 5 points): list ABC-4 as a dependency and check the key is unchanged | **Answered** | "Depends on" lists ABC-4 (#4) with design decision D1. AC8b checks the key ARN, `Enabled` state, alias target, and a no-change `terraform plan` in `infra/foundation/` as Administrator. Decision dated Dec 10 (Q3). |
