Source: https://github.com/Lakshmi100/abc-bank/issues/5

# ABC-5: Private network for the ABC Bank account

Labels: story, approved, infra, finops, abc-bank, dea-domain-4

**Story key:** `ABC-5` · **Draft ID:** FND-4 · **Readiness:** 96/100 READY ([story review](https://github.com/Lakshmi100/offers-platform-workspace/blob/main/stories/drafts/FND-4.story-review.md), [draft](https://github.com/Lakshmi100/offers-platform-workspace/blob/main/stories/drafts/FND-4.md))

**Approval:** review this story and comment with changes. To sign off, add the `approved` label and remove `needs-approval`; `/story` runs only on approved stories.

---

## User story

**As** the engineer building ABC Bank's systems,
**I want** a private network in the ABC Bank account that RDS and DMS can run in,
**so that** the core-banking database and change data capture never need to be on the internet.

## Context

Roadmap: "Networking for the ABC Bank account (RDS and DMS) using S3 gateway endpoints instead of a NAT gateway", and the FinOps guardrail "No NAT gateway" (`docs/00-roadmap.md` §4 Phase 1 and §6). ABC-6 (#6) places the database in this network; a later Phase 2 story places DMS in it.

## Requirements

1. A VPC exists in the ABC Bank account in `us-east-1`, with private subnets that meet the subnet requirements of RDS and DMS (RDS needs subnets in at least two Availability Zones).
2. Resources in the private subnets can reach Amazon S3 without going through the internet, and only S3 buckets that belong to this AWS organization, plus the AWS-owned buckets in `us-east-1` that AWS documents for **Amazon Linux 2023** package repositories and for **SSM Agent**. The design names each bucket and cites the AWS documentation page it comes from, so nothing is guessed. Amazon Linux 2 repositories are not included, because nothing here runs Amazon Linux 2.
3. Nothing in the private subnets can be reached from the internet, and nothing in them can reach the internet. This story attaches no internet gateway to the VPC; later stories follow the same rule and check it (for example ABC-6 (#6) AC9). No technical control prevents one being attached later.
3a. The VPC's default security group has no rules, so nothing gets network access by accident.
3b. Each private subnet has room for later stories (DMS, ABC-6 (#6)'s access path, test instances): at least 200 free IP addresses after this story.
3c. The ABC Bank account's **default VPC in `us-east-1` is deleted**, so nothing can be launched into a public subnet by accident.
4. Other `abc-bank` Terraform roots can find the VPC and its private subnets by name or tag, without hard-coding IDs.
5. The network persists between sessions. Any part of it billed by the hour is not created by this story; stories that need such parts (for example, ABC-6 (#6)'s engineer access path) create and destroy them per session.

## Constraints

| Area | Constraint |
|---|---|
| Personal data | Not applicable: no data. The network is the boundary for the personal data stored once the customers table exists (a later Phase 2 story). |
| Card data (PCI) | Same as personal data. |
| Network and access | No NAT gateway, no internet gateway route from private subnets, no public subnets. |
| Encryption | Not applicable. |
| Cost | Persistent and free of hourly charges: VPC, subnets, route tables, S3 gateway endpoint. |
| Tagging | Every resource carries the four cost tags. |
| Downstream compatibility | The design must leave room for DMS in the same private subnets and for the engineer access path in ABC-6 (#6). |

## Acceptance criteria

- [ ] **AC1** `aws ec2 describe-subnets` shows at least two private subnets in the VPC, in at least two different Availability Zones.
- [ ] **AC2** No route table associated with the VPC's subnets has a route to an internet gateway or a NAT gateway; `aws ec2 describe-nat-gateways` for the VPC returns none.
- [ ] **AC3** An S3 gateway endpoint is attached to the private subnets' route tables, and its endpoint policy allows only buckets whose `aws:ResourceOrgID` is this organization's, plus exactly the AWS-owned buckets the design names for requirement 2 (Amazon Linux 2023 repositories and SSM Agent, each with its AWS documentation source).
- [ ] **AC3a** `aws ec2 describe-internet-gateways` shows none attached to this VPC.
- [ ] **AC3b** The VPC's default security group has no inbound and no outbound rules.
- [ ] **AC3c** `aws ec2 describe-subnets` shows at least 200 available IP addresses in each private subnet.
- [ ] **AC3d** `aws ec2 describe-vpcs --filters Name=is-default,Values=true` in `us-east-1` returns no VPC.
- [ ] **AC4** No subnet in the VPC has `MapPublicIpOnLaunch: true`.
- [ ] **AC5** Every resource the story creates has the four cost tags with the values in `AGENTS.md` (checked with the Resource Groups Tagging API).
- [ ] **AC6** None of the resources this story creates appears in AWS pricing as billed by the hour (the PR lists each resource type and its pricing).
- [ ] **AC7** A Terraform root that looks up the VPC and private subnets by name or tag plans without errors when run as the **ABCBankEngineering** role, as ABC-6 (#6) will.
- [ ] **AC8** Running `terraform destroy` in a session root leaves the VPC, subnets and endpoint in place.
- [ ] **AC8a** The PR states the network's monthly cost ($0: no resource here is billed).
- [ ] **AC8b** After this story's apply, the ABC-4 (#4) KMS key and its alias `abc-bank-kms-key` are unchanged: same key ARN, still `Enabled`, and the alias still points at it. `terraform plan` in `infra/foundation/`, run as the Administrator role, shows no changes.
- [ ] **AC9** `terraform fmt -check` and `terraform validate` pass.

## Out of scope

- Interface VPC endpoints (e.g. for Systems Manager) and anything else billed by the hour
- The engineer access path to RDS (ABC-6 (#6))
- Networking in the Offers Platform or management accounts
- VPC flow logs
- A DynamoDB gateway endpoint (nothing in Phase 2 uses DynamoDB)
- Default VPCs in other regions

## Depends on

- FND-3 (Lakshmi100/aws-foundations#3): the ABC Bank account and the administrator and engineering roles.
- ABC-3 (#3): Terraform state storage.
- ABC-4 (#4): the KMS key and alias in `infra/foundation/`, which this network shares (ABC-4's design decision D1).

## Decisions

- Nov 1, 2026: the default VPC in `us-east-1` is deleted.
- Dec 10, 2026, answers at the readiness gate: the S3 endpoint allows the AWS-owned buckets AWS documents for Amazon Linux 2023 repositories and SSM Agent in `us-east-1`, each name cited from AWS documentation, and not Amazon Linux 2 (Q1); AC7's lookup must work as the engineering role (Q2); ABC-4 is a dependency and AC8b checks the key and alias are unchanged (Q3).
- **Proposed defaults, for the approver to confirm:** S3 endpoint limited to the organization's buckets plus the AWS-owned package and Systems Manager buckets; at least 200 free IPs per private subnet; the default security group emptied.

## Open questions

None.


