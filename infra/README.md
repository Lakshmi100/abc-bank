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
