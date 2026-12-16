# Design feedback: ABC-5

## Round 1 (2026-12-10): approved

Human decision at the design gate:

> Approved

This accepts the four recommendations made at the gate:

1. **A third AWS-owned bucket, `aws-ssm-us-east-1`, read-only (`s3:GetObject`).**
   AWS's SSM Agent page says this bucket holds modules used by SSM documents,
   and lists `AWS-UpdateSSMAgent` among the documents that use it. Without it,
   agent updates could fail in this network. The design's list (3.2) and AC3's
   "exactly" check now have three AWS-owned buckets.
2. **Keep the test plan's real-traffic probe (TC16 to TC19).** A short-lived
   function in the private subnets proves that reads from the organization's
   buckets work, reads from an outside bucket are refused, and the internet
   can't be reached. Everything it creates is deleted, and it costs cents.
3. **Replace ABC-3's TC28** with "no resource's tags override a cost tag"
   (design D3, Q6). Test-plan TC53 therefore expects ABC-3's offline tests to
   pass unedited *except* this approved replacement.
4. **Accept the rest of the design's choices:** D1 to D5 and the recommended
   answers to Q3 to Q7: the VPC range `10.20.0.0/16`, tagging the adopted AWS
   defaults (8 resources), comparing the key with the `KeyId` and
   `CreationDate` recorded before apply, and the guarded default-VPC script.

## Q1: bucket names confirmed by the orchestrator

Both names were checked against AWS documentation on 2026-12-10:

| Bucket | Source |
|---|---|
| `al2023-repos-us-east-1-de612dc2` | Amazon Linux 2023 User Guide, Kernel Live Patching, "Policy requirements" (https://docs.aws.amazon.com/linux/al2023/ug/live-patching.html): `arn:aws:s3:::al2023-repos-region-de612dc2/*`, "Amazon S3 bucket containing AL2023 repositories", for VPC endpoint policies. The repository page (https://docs.aws.amazon.com/linux/al2023/ug/managing-repos-os-updates.html) shows the same bucket in its mirror URLs. |
| `amazon-ssm-us-east-1` | Systems Manager User Guide, SSM Agent technical details, "Required bucket permissions" (https://docs.aws.amazon.com/systems-manager/latest/userguide/ssm-agent-technical-details.html): `arn:aws:s3:::amazon-ssm-region/*`, "Required for updating SSM Agent installations". |
| `aws-ssm-us-east-1` | Same SSM page and table: `arn:aws:s3:::aws-ssm-region/*`, "modules required for use with Systems Manager documents", with `AWS-UpdateSSMAgent` among the listed documents. |

The SSM page's old URL (`ssm-agent-minimum-s3-permissions.html`) now redirects
to the technical-details page above. Cite the current URL.

Note for the probe: the AL2023 repository URLs use the dual-stack host
`s3.dualstack.<region>.amazonaws.com`. The VPC is IPv4 only, so TC18 should read
through that host name, to show that the gateway endpoint carries it.

## Round 2 (after the first AWS run), 2026-12-15

Owner's decision: "Yes, apply both".

1. **Move the default-VPC lookup out of the check block.** A data source
   nested in a `check` block is always deferred to apply, so every later
   `terraform plan -detailed-exitcode` in `infra/foundation/` exits 2 with
   "0 to add, 0 to change, 0 to destroy". That failed ABC-5 TC44, TC48 and
   TC51, and ABC-4 TC37. Design 3.1 changes to a top-level
   `data "aws_vpcs" "default"` (filter `is-default = true`) with
   `check "no_default_vpc"` asserting `length(data.aws_vpcs.default.ids) == 0`.
   The plan still warns if a default VPC comes back (AC3d evidence), and
   plans with no changes exit 0. The offline test
   `test_design_3_1_check_block_warns_if_a_default_vpc_comes_back` changes to
   match; the plan tests stay as they are.
2. **TC39 matches the text Terraform prints.** For a postcondition failure
   Terraform names the lookup as `data "aws_subnets" "private"`, not
   `data.aws_subnets.private`. The fixture already fails the plan correctly
   with the design's message; only the test's text match changes.
3. **Key ID in first-run.log.** TC46 reads `kms_key_id_before` from
   first-run.log, so the bare key ID (no account number) is committed there.
   The account ID stays redacted.

## Round 3 (PR open question), 2026-12-16

Owner's decision: "yes, switch TC46 and the log to hash". This replaces
round 2 item 3. The KMS key ID is not committed. Before the apply,
first-run.log records `kms_key_id_sha256_before: <hex SHA-256 of the KeyId>`
in place of `kms_key_id_before`. TC46 hashes the live key's `KeyId` and
compares the two, so the check stays exact without publishing the ID. The
creation date stays in plain text. Resource IDs (VPC, subnets, endpoint) stay
in the log.
