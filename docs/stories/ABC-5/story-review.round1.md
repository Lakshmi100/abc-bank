# Story review: ABC-5 Private network for the ABC Bank account

Round 1 · 2026-12-10

## Gate

The orchestrator reads this block. Keep it valid JSON and keep the keys exactly.

```json
{
  "key": "ABC-5",
  "round": 1,
  "score": 81,
  "threshold": 80,
  "verdict": "NEEDS_INFO",
  "blocking": ["B2"],
  "criteria": {"C1": 10, "C2": 16, "C3": 15, "C4": 15, "C5": 10, "C6": 5, "C7": 5, "C8": 5},
  "questions": 3
}
```

The score is above the threshold. The verdict is NEEDS_INFO only because of B2: AC3 refers to "the named AWS-owned buckets in requirement 2", and requirement 2 names no buckets. One answer (Q1) clears B2 and recovers 9 points.

## Scores

| # | Criterion | Score | Max | Evidence (quoted from the story) | Gaps |
|---|-----------|-------|-----|----------------------------------|------|
| C1 | Intent and context | 10 | 10 | "As the engineer building ABC Bank's systems, I want a private network in the ABC Bank account that RDS and DMS can run in, so that the core-banking database and change data capture never need to be on the internet." Context quotes roadmap §4 Phase 1 and §6 "No NAT gateway". It also links issue #5 and names ABC-6 (#6) as the next user. | None. Both roadmap quotes are in `offers-platform-workspace/docs/00-roadmap.md` (lines 109 and 181). |
| C2 | Requirements | 16 | 20 | R1 "private subnets ... in at least two Availability Zones"; R2 "only S3 buckets that belong to this AWS organization, plus the AWS-owned buckets in `us-east-1` that instances need for operating-system packages (Amazon Linux repositories) and the Systems Manager agent"; R3 "nothing in them can reach the internet"; R3a "default security group has no rules"; R3b "at least 200 free IP addresses"; R3c "default VPC in `us-east-1` is deleted"; R4 "by name or tag"; R5 "persists between sessions". | (1) R2 describes the AWS-owned buckets only by purpose. It doesn't say which Amazon Linux versions count (AL2, AL2023 or both), or which Systems Manager buckets count (agent install and update only, or also patch baselines, Distributor, document attachments and so on). That decides how wide the endpoint policy is (-4). |
| C3 | Acceptance criteria | 15 | 25 | R1→AC1, AC4; R2→AC3; R3→AC2, AC3a, AC4; R3a→AC3b; R3b→AC3c; R3c→AC3d; R4→AC7; R5→AC6, AC8, AC8a; tagging→AC5; lint→AC9. Most name a command and a concrete expected result ("returns no VPC", "at least 200 available IP addresses", "no inbound and no outbound rules"). | (1) AC3 "plus the named AWS-owned buckets in requirement 2": requirement 2 names none, so the tester can't decide whether a given extra statement in the endpoint policy passes or fails (-5; also B2). (2) AC7 "A Terraform root that looks up the VPC and private subnets by name or tag plans without errors" doesn't say which Identity Center role runs it. ABC-6 (#6) AC1 applies its session root as the engineering role, so a pass as Administrator would not show that ABC-6's lookup works. ABC-4 hit the same question for the key lookup (its design Q2) (-5). |
| C4 | Constraints | 15 | 15 | Constraints table covers every AGENTS.md item. Personal data: "Not applicable: no data." PCI: "Same as personal data." Network and access: "No NAT gateway, no internet gateway route from private subnets, no public subnets." Encryption: "Not applicable." Cost: "Persistent and free of hourly charges", plus AC6 and AC8a ($0 monthly). Tagging: "four cost tags", plus AC5. Downstream: "leave room for DMS in the same private subnets and for the engineer access path in ABC-6 (#6)", plus R3b. | None that cost points. The story doesn't say which role applies the network, but the FND-3 contract decides it (see "Nice to know"). |
| C5 | Scope boundaries | 10 | 10 | Out of scope: "Interface VPC endpoints ... and anything else billed by the hour", "The engineer access path to RDS (ABC-6 (#6))", "Networking in the Offers Platform or management accounts", "VPC flow logs", "A DynamoDB gateway endpoint (nothing in Phase 2 uses DynamoDB)", "Default VPCs in other regions". | None. The DynamoDB exclusion settles the gap with roadmap §6 ("S3 and DynamoDB gateway endpoints"). |
| C6 | Dependencies and inputs | 5 | 10 | "FND-3 (Lakshmi100/aws-foundations#3): the ABC Bank account and the administrator and engineering roles." "ABC-3 (#3): Terraform state storage." | Both are confirmed. FND-3 is in `aws-foundations/organization/identity_center.tf` (permission sets `Administrator` and `ABCBankEngineering`, both assigned to ABC Bank). ABC-3 is in `infra/bootstrap/` (bucket `abc-bank-offers-platform`). (1) Implied but not listed: ABC-4 (#4) and its root `infra/foundation/`. ABC-4's approved design (D1) puts this network in the same root as the KMS key ("ABC-5 adds `network.tf` here"). It names "An ABC-5 edit removes the key from the shared root" as a risk. ABC-6 AC8 also treats `infra/foundation/` as "ABC-4 (#4) and ABC-5 (#5)". The network will live beside the key and could break it, but the story doesn't mention ABC-4 (-5). |
| C7 | Free of design | 5 | 5 | "S3 gateway endpoint" and "no NAT gateway" give their reason (roadmap FinOps guardrail, "free of hourly charges"). "at least 200 free IP addresses" gives its reason (room for DMS, the access path and test instances). Deleting the default VPC gives its reason ("so nothing can be launched into a public subnet by accident"). AC3's `aws:ResourceOrgID` is the direct expression of R2's rule "belong to this AWS organization". | None that cost points. See "Design detail to confirm". |
| C8 | Open questions resolved | 5 | 5 | "Open questions: None." | No TBDs or contradictions inside the story. "Proposed defaults, for the approver to confirm" are scored as confirmed, because the issue carries the `approved` label (see "Nice to know"). |
| | **Total** | **81** | **100** | | |

## Blocking issues
| # | Issue | Where in the story |
|---|-------|--------------------|
| B2 | AC3 can't be tested as written. Its second half checks the endpoint policy against "the named AWS-owned buckets in requirement 2", and requirement 2 names no buckets, only purposes ("operating-system packages (Amazon Linux repositories) and the Systems Manager agent"). The tester has no list to compare the policy with. | Requirement 2; AC3 |

No other blocking issue applies. B1: no open questions, TBDs or internal contradictions. B3: FND-3 and ABC-3 both exist and are delivered. B4: nothing forbidden; the story keeps "Do not create NAT gateways". B5: no hourly-billed resources (R5, AC6). B6: no customer, account, card or transaction data is added or changed.

## Questions for the story owner
Ordered by points recovered, largest first.

| # | Resolves | Question | Why it matters |
|---|----------|----------|----------------|
| Q1 | B2, C3, C2 (9 points) | Which AWS-owned buckets must the S3 endpoint allow, besides the organization's? Name them, or name the AWS documentation list to use (for example "the AL2023 repository buckets and the SSM Agent buckets AWS lists for `us-east-1`"), and say whether Amazon Linux 2 repositories are included. | AC3 can't pass or fail without a list, so the architect would pick a list and the tester would test against a different one. The list also decides how wide the endpoint policy is: the full Systems Manager list includes patching and Distributor buckets that only some uses need. |
| Q2 | C3 (5 points) | Must AC7's lookup root plan successfully as the `ABCBankEngineering` role, or as any role? | ABC-6 applies its session root as the engineering role (ABC-6 AC1), so that is the role whose lookup has to work. Under FND-3 that role has `ec2:Describe*`, so a tag-based lookup should work. But a test run as Administrator would pass even if it didn't. |
| Q3 | C6 (5 points) | Should "Depends on" list ABC-4 (#4), because the network goes into ABC-4's long-lived root `infra/foundation/` beside the KMS key (ABC-4 design D1)? If so, must this story show that the key and its alias are unchanged (for example, `terraform plan` after apply shows no change to them)? | ABC-4's design names an ABC-5 edit that removes the key from the shared root as a known risk. Without the dependency, the architect could choose a separate root against ABC-4's decision. And without a criterion, nothing in this story's tests would catch damage to the key. |

## Nice to know
Points that would not change the design, the tests or the delivery. No
points deducted; not counted in "questions".

1. **Who applies the network (checked against the delivered FND-3 contract).** In `aws-foundations/organization/policies.tf`, `ABCBankEngineering`'s `Ec2Session` statement is documented as "No VPC, subnet, route table, gateway or peering actions". It has no `CreateVpc`, `CreateSubnet`, `CreateRouteTable`, `AssociateRouteTable`, `CreateInternetGateway`, `AttachInternetGateway` or `DeleteVpc`. So only the Administrator permission set (AdministratorAccess) can create this network or delete the default VPC. That matches `infra/foundation/providers.tf`, which already applies the root with the admin profile.
2. **The ACs fit the contract.** Engineering has `ec2:Describe*` and `ec2:Get*` (`Ec2Read`) and `tag:Get*` (`CostTagRead`). So AC1–AC5 and AC7 can be checked as engineering. Later stories can also do what they need in this VPC as engineering: security groups, network interfaces, interface endpoints, EC2 Instance Connect endpoints, `rds:*` and `dms:*` (subnet groups).
3. **R3's last sentence doesn't match FND-3.** R3 says "No technical control prevents one being attached later." Under FND-3 the engineering role cannot create or attach an internet gateway. Only Administrator (and `OrganizationAccountAccessRole`) can. The owner may want to reword it. It doesn't change this story's design or tests.
4. **R3a and R2 are not protected from later drift.** Engineering has `ec2:AuthorizeSecurityGroupIngress/Egress` (it could add rules to the default security group) and `ec2:ModifyVpcEndpoint` / `ec2:DeleteVpcEndpoints` (it could widen or remove the S3 endpoint policy). The story only requires the state at delivery, as ABC-6 AC9 does for gateways.
5. **IPv6.** AC2 and AC3a check internet and NAT gateways only. An egress-only internet gateway (IPv6) would also give internet egress. Nothing in the story asks for IPv6, so the reviewer assumes an IPv4-only network. If IPv6 is wanted, R3 needs a criterion for it.
6. **AC5 and AWS-created defaults.** AWS creates the VPC's main route table, default network ACL and default security group. With the foundation root's `default_tags`, any of them Terraform manages will be tagged anyway. The tester should decide which count as "resources the story creates".
7. **AC8 needs a session root to destroy.** None exists yet (ABC-6's comes later). A test fixture root, like ABC-4's `infra/tests/fixtures/key_lookup`, does the job.
8. **No behavioural S3 check.** AC3 checks the policy text. It does not show that an instance in the subnets can actually reach an organization bucket and is refused another bucket, which would need an hourly-billed instance. The owner accepted policy inspection.
9. **Deleting the default VPC** also removes its internet gateway, which fits ABC-6 AC9 ("in `us-east-1`, no ... internet gateway exists"). After that, any command that relies on the default VPC (for example `create-security-group` without `--vpc-id`) needs a VPC ID. `aws ec2 create-default-vpc` reverses the deletion.
10. **Story header.** "Readiness: 96/100 READY" comes from the draft review. "Draft ID: FND-4" collides with the delivered story FND-4 (`Lakshmi100/aws-foundations#4`, cost-allocation tags), which ABC-6 also lists. The "Proposed defaults, for the approver to confirm" line could be reworded as a dated decision now that the issue is approved.

## Design detail to confirm
Design choices found in the story. For each, keep it as a constraint (and add
the reason to the story) or remove it and leave it to the architect.

- **S3 gateway endpoint instead of a NAT gateway.** Reason given (roadmap FinOps guardrail, AGENTS.md "Do not create NAT gateways"). Keep.
- **`aws:ResourceOrgID` in AC3.** This is one way to enforce "only S3 buckets that belong to this AWS organization". Another is listing account IDs with `aws:ResourceAccount`. Keep it if the organization-wide condition is intended (it also covers accounts added later). Otherwise reword AC3 to check the outcome.
- **Deleting the default VPC (R3c, AC3d).** Reason given. How it is done (Terraform-managed or a documented one-off step) is left to the architect.
- **At least 200 free IPs per subnet (R3b).** Reason given. It implies /24 or larger subnets, because AWS reserves 5 addresses per subnet. The CIDR plan is left to the architect.
- **Resource Groups Tagging API in AC5.** A test method, not a design choice. No action needed.

## Earlier questions
Round 1 in this repo. The draft reviews in `offers-platform-workspace/stories/drafts/FND-4.story-review*.md` were for the draft, not for this gate.
