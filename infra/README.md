# infra: Terraform for the ABC Bank account

Every Terraform root in this repo keeps its state in one S3 bucket,
`abc-bank-offers-platform`, in `us-east-1` in the ABC Bank account. The bucket
is created by the `infra/bootstrap/` root. Roots are split by lifecycle
(bootstrap, long-lived, session); see `AGENTS.md` "Terraform roots".

The state bucket has:

- S3-native state locking (`use_lockfile`): the lock is `<key>.tflock` in the
  same bucket. There is no DynamoDB table.
- Versioning, with every old version kept, so a damaged state can be restored.
- Encryption at rest with SSE-S3 (`AES256`). The switch to the customer-managed
  KMS key follows ABC-4.
- All four public-access-block settings on, and ACLs disabled.
- A bucket policy that denies any request without TLS, and denies every
  principal except the Administrator SSO role, the ABCBankEngineering SSO role
  and `OrganizationAccountAccessRole`.
- The four cost tags, through the provider's `default_tags`.

## 1. Prerequisites

- Terraform >= 1.10 (the first version with `use_lockfile`).
- AWS CLI v2.
- The `fnd-abc-bank-admin` profile (Administrator in the ABC Bank account),
  set up as in the `aws-foundations` README "CLI profiles". Sign in with
  `aws sso login --profile fnd-abc-bank-admin`.

Before anything else, check you are in the ABC Bank account:

```sh
export AWS_PROFILE=fnd-abc-bank-admin
aws sts get-caller-identity
```

Compare `Account` with the ABC Bank account ID in the `aws-foundations`
`organization/` outputs. If they differ, stop: never apply this Terraform to
any other account.

## 2. Bootstrap from an empty account

This is a one-off first run. Its log goes into the pull request that runs it.
Run every command with `AWS_PROFILE=fnd-abc-bank-admin`.

1. **Name check.** The bucket name must be free:

   ```sh
   aws s3api head-bucket --bucket abc-bank-offers-platform
   ```

   It must fail with a 404 (Not Found). A 403 (Forbidden) means another
   account owns the name: stop. The name is FND-3's existing grant, so it is
   changed only by reopening FND-3, never in this repo alone.

2. **Create the bucket with local state.** The backend can't point at a bucket
   that does not exist yet, so move `backend.tf` aside for the first apply:

   ```sh
   cd infra/bootstrap
   mv backend.tf backend.tf.off
   terraform init -lockfile=readonly
   terraform apply
   ```

3. **Move the bootstrap state into the bucket:**

   ```sh
   mv backend.tf.off backend.tf
   terraform init -migrate-state -force-copy
   ```

4. **Delete the local state files** (they are now in the bucket):

   ```sh
   rm -f terraform.tfstate terraform.tfstate.backup
   ```

5. **Check** that Terraform reads the state from the bucket:

   ```sh
   terraform state list
   terraform plan -detailed-exitcode
   ```

   `state list` shows `aws_s3_bucket.state` and the other bucket resources;
   `plan` exits 0 (no changes).

After the first run, anyone working on bootstrap runs `terraform init` in
`infra/bootstrap/` of a fresh clone; the state comes from the bucket.

`terraform destroy` in bootstrap fails on purpose: the bucket has
`prevent_destroy = true` and `force_destroy = false`. The bucket is long-lived
and no session ever removes it.

## 3. Using the bucket from a new root

Copy this block into the new root's `backend.tf`:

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

Key rule: the key is the root's path under `infra/` followed by
`/terraform.tfstate`, for example `foundation/terraform.tfstate` or
`core-banking-db/terraform.tfstate`. One key per root; keys are never shared
and never nested inside another root's prefix.

Do not add `dynamodb_table`, `profile`, `role_arn`, `access_key`,
`secret_key` or `kms_key_id`. Credentials come from `AWS_PROFILE`. `make test`
checks every root's backend against these rules.

A root also follows the layout of `infra/bootstrap/`: `versions.tf`
(Terraform `>= 1.10, < 2.0`, `hashicorp/aws ~> 6.0`), `providers.tf`
(`us-east-1`, `default_tags { tags = var.cost_tags }`), `variables.tf`,
`main.tf`, `outputs.tf`, and a committed `.terraform.lock.hcl` generated with:

```sh
terraform providers lock -platform=darwin_arm64 -platform=darwin_amd64 -platform=linux_amd64
```

If a second run starts while another holds the lock, it fails at once with
"Error acquiring the state lock". Wait for the first run to finish; never
delete a `.tflock` object that a running Terraform holds.

## 4. State rules

- **No secrets in state.** Roots keep secrets out of state: for example RDS
  uses `manage_master_user_password = true`, and other secrets use write-only
  or ephemeral arguments. State holds resource identifiers and configuration
  only, never personal or card data.
- Use the `fnd-abc-bank-engineering` profile for session roots, and the
  `fnd-abc-bank-admin` profile for bootstrap and long-lived roots.
- Never commit state, `.terraform/` or `.tfvars` with secrets.

## 5. Restoring a damaged state

The engineering role cannot read old versions, so restores run as admin
(`AWS_PROFILE=fnd-abc-bank-admin`). Make sure no Terraform run is using the
root, then:

1. List the versions of the root's key and pick the last good one:

   ```sh
   aws s3api list-object-versions \
     --bucket abc-bank-offers-platform \
     --prefix core-banking-db/terraform.tfstate
   ```

2. Copy that version back onto the same key (it becomes the current version;
   the damaged one stays in the history):

   ```sh
   aws s3api copy-object \
     --bucket abc-bank-offers-platform \
     --key core-banking-db/terraform.tfstate \
     --copy-source "abc-bank-offers-platform/core-banking-db/terraform.tfstate?versionId=<version-id>"
   ```

3. Run `terraform plan` in the root and check it matches what exists.

## 6. Recovery

If the bucket policy locks everyone out (for example a wrong role pattern):

1. Sign in through `OrganizationAccountAccessRole` from the management
   account. The policy still lets it in; fix the variables and re-apply
   bootstrap.
2. As a last resort, the account root user deletes the bucket policy
   (`aws s3api delete-bucket-policy --bucket abc-bank-offers-platform`), and
   then bootstrap is re-applied as admin to put the corrected policy back.

## 7. Cost

The bucket is long-lived and has nothing billed by the hour. State is under
1 MB including old versions (under $0.01 a month), and a few thousand
PUT/GET/LIST requests a month cost under $0.05. SSE-S3 is free.
**Expected monthly cost: under $0.10.**

## 8. Foundation: the core-banking KMS key

The `infra/foundation/` root is long-lived. It holds the customer-managed KMS
key `alias/abc-bank-kms-key`, which encrypts core-banking data: the RDS
database, its secrets and exported logs, and DMS.

### Applying foundation

Check the account first (section 1), then run as admin:

```sh
export AWS_PROFILE=fnd-abc-bank-admin
cd infra/foundation
terraform init -lockfile=readonly
terraform plan -out=foundation.tfplan
terraform apply foundation.tfplan
terraform plan -detailed-exitcode
```

The last command must exit 0 (no changes). Run it as admin too: the engineering
role can't read the key's policy, tags or rotation.

After the first apply, the engineering role can take about 5 minutes to get
access to the key, because its permissions depend on the new alias.

`terraform destroy` in foundation fails on purpose: the key and its alias have
`prevent_destroy = true`. Don't rename the alias: the engineering role's
permissions only work with this name.

### Looking up the key from another root

Find the key by its alias, never by a hard-coded ID or ARN:

```hcl
data "aws_kms_key" "core_banking" {
  key_id = "alias/abc-bank-kms-key"
}
# use data.aws_kms_key.core_banking.arn
```

Do not use `data "aws_kms_alias"`: it needs `kms:ListAliases`, which the
engineering role does not have.

### Cost

Nothing is billed by the hour. **Expected monthly cost: about $1 plus
requests** (the first 20,000 a month are free). AWS adds $1 a month after each
of the first two yearly rotations, so about $3 from year three.

## 9. Foundation: the private network

`infra/foundation/network.tf` holds the account's private network in
`us-east-1`. It is long-lived, like the key, and lives in the same root.

- VPC `abc-bank` (`10.20.0.0/16`, DNS support and host names on, no IPv6).
- Two private subnets, `10.20.0.0/24` in `use1-az1` and `10.20.1.0/24` in
  `use1-az2` (Availability Zone IDs), tagged `tier = private`. Each leaves 251
  usable addresses. No subnet gives out public or IPv6 addresses.
- One private route table for both subnets, with only the local route and
  the S3 endpoint's route. The VPC's main route table is adopted with no
  routes and is not used.
- No internet gateway, NAT gateway, egress-only gateway, public subnet or
  Elastic IP. Do not add one: the network has no way to the internet.
- The default security group is adopted with no rules, and the default
  network ACL is adopted with AWS's own allow-all rules, so both are tagged.
- An S3 gateway endpoint on the private route table. Its policy allows only
  buckets in the organization (`aws:ResourceOrgID`, the organization ID read
  with `aws_organizations_organization`) and `s3:GetObject` on three
  AWS-owned buckets: `al2023-repos-us-east-1-de612dc2` (Amazon Linux 2023
  packages), `amazon-ssm-us-east-1` and `aws-ssm-us-east-1` (SSM Agent).
  `network.tf` cites the AWS page for each. Requests that name no bucket,
  such as `ListBuckets`, are denied.

### Applying the network

Apply foundation as admin, as in section 8, but check the saved plan before
applying it: the KMS key and alias must not change.

```sh
export AWS_PROFILE=fnd-abc-bank-admin
cd infra/foundation
aws kms describe-key --key-id alias/abc-bank-kms-key \
  --query 'KeyMetadata.[KeyId,KeyState,CreationDate]'
terraform init -lockfile=readonly
terraform plan -out=foundation.tfplan
terraform show -json foundation.tfplan > foundation-plan.json
terraform apply foundation.tfplan
terraform plan -detailed-exitcode
```

Record the key's ID and creation date before applying. In
`foundation-plan.json`, every `aws_kms_*` change must be `["no-op"]` and every
other change `["create"]`; if not, stop. After the apply the alias must
resolve to the same key ID and creation date. Delete `foundation.tfplan` and
`foundation-plan.json` afterwards; never commit them. The last command must
exit 0 with no `no_default_vpc` warning once the default VPC is gone.

### Deleting the default VPC

AWS creates a default VPC, with public subnets and an internet gateway, in
every new account. It is deleted once, as admin, with a guarded script.
Check the account first (section 1), then do a dry run and read its JSON
report:

```sh
export AWS_PROFILE=fnd-abc-bank-admin
python infra/scripts/delete_default_vpc.py --account-id <ABC Bank account ID>
python infra/scripts/delete_default_vpc.py --account-id <ABC Bank account ID> --delete
```

The script works only in `us-east-1`. It refuses (exit 2, deletes nothing),
even in a dry run, if the caller is in another account or if anything still
uses the default VPC: network interfaces, instances in any state, VPC
endpoints, NAT gateways, peering connections, VPN gateways, transit gateway
attachments, egress-only gateways, or security groups, route tables or
network ACLs other than the defaults. The report names each blocker.
Otherwise `--delete` detaches and deletes the internet gateway, deletes each
subnet and then the VPC. With no default VPC it prints "no default VPC" and
exits 0, so a re-run is safe. Keep both JSON reports in the story's run log.

From then on, every foundation `terraform plan` warns (check
`no_default_vpc`) if a default VPC comes back.

To undo, an admin runs `aws ec2 create-default-vpc`. The new default VPC has
new IDs.

### Looking up the network from another root

Find the VPC by its `Name` tag and the subnets by the `tier` tag, never by a
hard-coded ID:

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
# use data.aws_vpc.core_banking.id and data.aws_subnets.private.ids
```

Both data sources only call `ec2:Describe*`, which the engineering role has.
`aws_subnets` returns an empty list when nothing matches, so check that it
found two subnets (see `infra/tests/fixtures/network_lookup/`).

The engineering role can't change the VPC, subnets, route tables or gateways.
It can change security group rules and the endpoint policy, so an admin
`terraform plan` in foundation is how drift shows up.

### Cost

The VPC, subnets, route tables and their associations, the default security
group and network ACL, and the S3 gateway endpoint are all free, and nothing
is billed by the hour. **Expected monthly cost: $0.** Traffic through the S3
gateway endpoint has no endpoint charge.
