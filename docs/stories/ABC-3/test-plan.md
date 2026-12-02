# Test plan: ABC-3 Terraform state storage for the ABC Bank account

Written from the story only, independently of the design.

## How these tests run

- Framework and location (from `AGENTS.md`): pytest, in `infra/bootstrap/tests/`
  beside the bootstrap code. Checks of Terraform and AWS state are pytest tests
  that shell out to `terraform` / `aws` or call boto3.
- **Runs** column:
  - **offline**: no AWS credentials needed (static checks of the repo,
    `terraform fmt`, `terraform validate` with `-backend=false`).
  - **real AWS**: runs against the ABC Bank account in `us-east-1`, only when
    explicitly enabled (e.g. a pytest marker such as `aws` that is skipped by
    default). Read-only unless the case says otherwise.
  - **real AWS (simulator)**: calls `aws iam simulate-principal-policy` only.
    Denials are never checked with real destructive or unauthorised calls.
  - **manual**: checked by the reviewer, not by pytest.
- The story creates no hourly-billed resources. The only resources tests create
  are a **throwaway test root** (a temporary directory whose Terraform config
  uses no billable AWS resources, e.g. `terraform_data` / `time_sleep`) and its
  state object in the bucket. A session fixture creates it once for TC05 to
  TC16 and TC35 to TC37, and its teardown (TC44) runs even if a test fails.
- `<bucket>` and `<key>` below mean the bucket name and state keys documented
  in `infra/README.md`; tests read them from there (or from the backend config),
  never hard-code an account ID.

## Cases

| ID | Covers (AC #) | Type | Runs | Scenario | Expected result |
|----|---------------|------|------|----------|-----------------|
| TC01 | AC1, R1, R4 | positive | real AWS (one-off, first run) | Follow `infra/README.md` step by step, as written, in an ABC Bank account that has no state bucket yet (bootstrap init, apply, then move bootstrap state into the bucket). | Every command exits 0 with no errors. `aws s3api head-bucket --bucket <bucket>` succeeds; `get-bucket-location` returns `us-east-1` (null `LocationConstraint`); the bucket's owner account equals the ABC Bank account ID from `sts get-caller-identity`. |
| TC02 | AC1, R4 | positive | offline | Read `infra/README.md`. | File exists; it names `infra/bootstrap/`; it gives the commands to create the bucket, the step that moves the bootstrap state into the bucket, and the backend settings other roots use (bucket, key convention, region `us-east-1`, locking setting). |
| TC03 | AC1 | boundary | real AWS | Run `terraform plan -detailed-exitcode` in `infra/bootstrap/` after the bucket already exists (re-running the README is safe). | Exit code 0: no changes. No error about the bucket already existing. (Also satisfies the long-lived-root rule in `AGENTS.md`: plan shows no changes after apply.) |
| TC04 | AC1, R1 | negative | offline | Scan `infra/bootstrap/*.tf` for region and account IDs. | Provider and backend region is `us-east-1`; no 12-digit account ID literal anywhere in `infra/` Terraform files. |
| TC05 | AC2, R1 | positive | real AWS (creates throwaway root) | In a new temp directory, write a throwaway root with a `terraform_data` resource and the backend settings copied from `infra/README.md`, with a unique key (e.g. `test/abc-3-<uuid>/terraform.tfstate`). Run `terraform init` and `terraform apply -auto-approve`. | Both exit 0. `aws s3api head-object --bucket <bucket> --key <test key>` succeeds. No `terraform.tfstate` file exists in the temp directory. `terraform state list` shows the `terraform_data` resource. |
| TC06 | AC2, R5 | regression | real AWS | Record the bootstrap state object's current `VersionId` and ETag before TC05; compare after TC05. | Bootstrap state object is unchanged (same `VersionId`): the throwaway root's state did not overwrite or collide with it. |
| TC07 | AC2 | negative | real AWS | Throwaway root with the documented backend settings but `region` changed to another region (e.g. `us-west-2`), `terraform init`. | Init fails (bucket is in `us-east-1`, not elsewhere); no state object is created anywhere for this key. |
| TC08 | AC2a, R4 | positive | real AWS | `git clone` the branch into a fresh temp directory (no `.terraform/`, no local state), `cd infra/bootstrap`, `terraform init`, `terraform state list`. | Init exits 0 using the S3 backend; `state list` exits 0 and lists the bucket resource (and any other bootstrap resources). No `terraform.tfstate` file is created in the clone. |
| TC09 | AC2a, R4 | negative | offline | `git ls-files` for the whole repo; read `.gitignore`. | No `*.tfstate`, `*.tfstate.backup`, `.terraform/` or `*.tfvars` with secrets are tracked; `.gitignore` excludes `*.tfstate*` and `.terraform/`. |
| TC10 | AC2a, R1, R4 | positive | offline | Parse `infra/bootstrap/*.tf`. | The bootstrap root declares a `backend "s3"` block (not local), with region `us-east-1` and the bucket named in `infra/README.md`. |
| TC11 | R1 | regression | offline | Parse every Terraform root under `infra/` (each directory with a `terraform` block). | Every root declares `backend "s3"` with the documented bucket and `us-east-1`, and no two roots share a state key. Guards future roots (ABC-4 onwards). |
| TC12 | AC3, R2 | positive | real AWS | Throwaway root with a `time_sleep` of ~60 s (no AWS resources). Start `terraform apply -auto-approve` in the background; once it has acquired the lock (e.g. after 10 s), start a second `terraform apply -auto-approve -lock-timeout=0` on the same root. | Second apply exits non-zero, and its output contains "Error acquiring the state lock". The first apply completes with exit 0 and its state is intact. |
| TC13 | AC3, R2 | negative | real AWS | While a long apply holds the lock (as TC12), run `terraform plan -lock-timeout=0` and `terraform destroy -auto-approve -lock-timeout=0`. | Both fail with "Error acquiring the state lock"; the throwaway resource is not destroyed. |
| TC14 | AC3, R2 | boundary | real AWS | After the first apply in TC12 finishes, run `terraform apply -auto-approve -lock-timeout=0` again. | Exits 0: the lock was released, no stale lock left (and, if the design uses a lock store, it holds no entry for this key afterwards). |
| TC15 | AC4, R3 | positive | real AWS | In the throwaway root, apply twice, each time changing an input of the `terraform_data` resource so state changes. `aws s3api list-object-versions --prefix <test key>`. | At least two versions of the state object; the non-current version can be fetched with `get-object --version-id` and is valid state JSON with a lower `serial` than the current one. |
| TC16 | AC4, R3 | boundary | real AWS | Restore: copy the previous version of the throwaway state over the current one (`copy-object` with `?versionId=`), then `terraform plan` in the throwaway root. | Plan reflects the earlier state (shows the input change to re-apply), proving a damaged state can be restored from an earlier version. |
| TC17 | AC4, R3 | positive | real AWS | `aws s3api get-bucket-versioning --bucket <bucket>`. | `Status` is `Enabled`. |
| TC18 | AC4, R3 | negative | real AWS | `aws s3api get-bucket-lifecycle-configuration --bucket <bucket>`. | Either no lifecycle configuration, or no rule that expires noncurrent versions of state objects (see Question Q4). |
| TC19 | AC5 | positive | real AWS | `aws s3api get-public-access-block --bucket <bucket>`. | `BlockPublicAcls`, `IgnorePublicAcls`, `BlockPublicPolicy`, `RestrictPublicBuckets` are all `true`. |
| TC20 | AC5 | positive | real AWS | `aws s3api get-bucket-policy --bucket <bucket>`; parse the JSON. | A `Deny` statement for `s3:*` (or all actions) on both `arn:aws:s3:::<bucket>` and `arn:aws:s3:::<bucket>/*`, for all principals, with condition `Bool` `aws:SecureTransport` = `false`. |
| TC21 | AC5 | negative | real AWS (simulator) | `simulate-principal-policy` for the administrator role, action `s3:GetObject` on the state key, with the bucket policy as resource policy and context `aws:SecureTransport=false`. Repeat with `s3:PutObject`. | Decision `explicitDeny` for both. |
| TC22 | AC5 | negative | real AWS (read-only) | Unsigned request: `aws s3api get-object --no-sign-request --bucket <bucket> --key <bootstrap key>`; and `aws s3api get-bucket-policy-status`. | Unsigned request is refused (AccessDenied); `PolicyStatus.IsPublic` is `false`. |
| TC23 | AC5 | negative | real AWS (read-only) | Plain-HTTP request by an allowed role: `aws s3api head-object --endpoint-url http://s3.us-east-1.amazonaws.com --bucket <bucket> --key <bootstrap key>`. | Refused (403 / AccessDenied), even though the same call over HTTPS succeeds. |
| TC24 | AC6 | positive | real AWS | `aws s3api get-bucket-encryption --bucket <bucket>`. | A default encryption rule exists, with the `SSEAlgorithm` the story intends (`AES256` for SSE-S3, or `aws:kms` with the `aws/s3` key; see Question Q3). |
| TC25 | AC6 | boundary | real AWS | `aws s3api head-object` on the bootstrap state object and on the throwaway state object. | `ServerSideEncryption` is set on each object (same algorithm as TC24), i.e. state written via the backend is actually encrypted, not only the bucket default. |
| TC26 | AC7 | positive | real AWS | `aws s3api get-bucket-tagging --bucket <bucket>`. | Tags include exactly these key/value pairs (case-sensitive): `data-product=abc-bank`, `environment=dev`, `owner=Lakshmi100`, `cost-center=offers-platform-portfolio`. |
| TC27 | AC7 | positive | real AWS | For every taggable AWS resource in `terraform state list` of `infra/bootstrap/` (including a lock store, e.g. a DynamoDB table, if the design uses one), read its tags. | Each carries the four tags with the values in TC26. If no separate lock store exists, the test records that and passes on the bucket alone. |
| TC28 | AC7 | negative | offline | Parse `infra/bootstrap/*.tf`. | The four tags are set (provider `default_tags` or per resource) with the exact values; no resource opts out of them. |
| TC29 | AC7a | positive | real AWS (simulator) | `simulate-principal-policy` for the ABC Bank administrator role (Identity Center role from FND-3), actions `s3:GetObject`, `s3:PutObject`, resource the state key (bootstrap key and a sample root key), bucket policy as resource policy, `aws:SecureTransport=true`. | `allowed` for both actions on both keys. |
| TC30 | AC7a | positive | real AWS (simulator) | As TC29 for the ABC Bank engineering role. | `allowed` for both actions on both keys. |
| TC31 | AC7a | positive | real AWS (simulator) | As TC29 for `OrganizationAccountAccessRole`. | `allowed` (recovery access is kept). |
| TC32 | AC7a | negative | real AWS (simulator) | `aws iam list-roles` in the account. For every role except the administrator role, the engineering role, `OrganizationAccountAccessRole`, and service-linked roles (path `/aws-service-role/`), simulate `s3:GetObject` and `s3:PutObject` on the state key with the bucket policy, `aws:SecureTransport=true`. | Every simulated role gets `implicitDeny` or `explicitDeny` for both actions. The test fails if the filtered list is empty only when no other roles exist; it logs the roles checked. |
| TC33 | AC7a | negative | real AWS (simulator) | A role created by the engineering role under the FND-3 permissions boundary simulates `s3:GetObject` / `s3:PutObject` on the state key. | Denied, if the story owner confirms such roles must be denied (Question Q2). Pending that answer; the test is written but marked expected-to-decide. |
| TC34 | AC7a, network | negative | real AWS | Parse the bucket policy JSON. | No `Allow` statement with `Principal` `"*"` or `{"AWS": "*"}` without a restricting condition, and no principal from any account other than ABC Bank. |
| TC35 | AC7a | boundary | real AWS (simulator) | As TC29/TC30, action `s3:ListBucket` on the bucket for the administrator and engineering roles. | `allowed` (Terraform's S3 backend needs to list the bucket to read state; see Question Q8). |
| TC36 | AC8, R5 | positive | real AWS (destroys throwaway resources only) | Record the bucket's object keys and current `VersionId`s (excluding the throwaway key). Run `terraform destroy -auto-approve` in the throwaway root. | Destroy exits 0. `head-bucket` still succeeds; versioning still `Enabled`; every recorded key is still present with the same current `VersionId`. |
| TC37 | AC8, R5 | regression | real AWS | After TC36, run `terraform state list` in `infra/bootstrap/`. | Exits 0 and lists the same resources as before the destroy. |
| TC38 | AC8, R5 | regression | offline | Scan every root under `infra/` other than `infra/bootstrap/`. | No other root declares the state bucket (no `aws_s3_bucket` or related resource with the state bucket's name), so destroying any of them cannot remove it. |
| TC39 | AC8a | positive | manual | Read the PR description. | It states the expected monthly cost of the bucket, and the figure is under $0.50. |
| TC40 | AC8a | boundary | real AWS | Sum the size of all object versions in the bucket (`list-object-versions`) after the tests. | Total storage is well under the size that would cost $0.50/month at S3 Standard pricing (i.e. far below ~20 GB); state files are kilobytes. |
| TC41 | AC9 | positive | offline | `terraform fmt -check -recursive infra/bootstrap`. | Exit 0. |
| TC42 | AC9 | positive | offline | `terraform -chdir=infra/bootstrap init -backend=false` then `terraform -chdir=infra/bootstrap validate`. | Both exit 0. |
| TC43 | AC9 | regression | offline | `make test` and `make lint` from the repo root (`AGENTS.md`: the first story adding code adds the Makefile). Also check every `variable` and `output` in `infra/bootstrap/` has a non-empty `description`. | Makefile exists; both targets exit 0; all variables and outputs are documented. |
| TC44 | AC2, AC8 | regression | real AWS (cleanup) | Fixture teardown, always run: destroy the throwaway root if not already destroyed, delete every version and delete marker of the throwaway state key only, remove the temp directory. | Afterwards `list-object-versions --prefix <test key>` returns nothing; no other key in the bucket is touched; no lock entry for the test key remains. |
| TC45 | network | negative | offline | Scan `infra/` Terraform. | No `aws_iam_user`, `aws_iam_access_key`, or public bucket ACL/policy resources (`AGENTS.md`: no IAM users or long-lived keys; no public endpoints). |

Types: positive, negative, boundary, regression.

## Acceptance criteria coverage
| AC # | Criterion | Cases |
|------|-----------|-------|
| AC1 | Following `infra/README.md` from an empty account creates the state storage without errors | TC01, TC02, TC03, TC04 |
| AC2 | Throwaway test root with documented backend settings runs `init` and `apply` with state in the bucket | TC05, TC06, TC07, TC44 |
| AC2a | `terraform state list` in `infra/bootstrap/` works from a fresh clone | TC08, TC09, TC10 |
| AC3 | Second concurrent `apply` fails with a state-lock error | TC12, TC13, TC14 |
| AC4 | After two state-changing applies, at least two versions of the state file | TC15, TC16, TC17, TC18 |
| AC5 | Four public-access blocks on; bucket policy denies non-TLS | TC19, TC20, TC21, TC22, TC23 |
| AC6 | Encryption at rest enabled | TC24, TC25 |
| AC7 | Bucket (and lock store, if any) has the four cost tags | TC26, TC27, TC28 |
| AC7a | Simulator: Get/Put allowed for admin and engineering, denied for other roles except `OrganizationAccountAccessRole` and service-linked roles | TC29, TC30, TC31, TC32, TC33, TC34, TC35 |
| AC8 | Destroying the throwaway root leaves the bucket and every other root's state | TC36, TC37, TC38, TC44 |
| AC8a | PR states expected monthly cost under $0.50 | TC39, TC40 |
| AC9 | `terraform fmt -check` and `terraform validate` pass for bootstrap | TC41, TC42, TC43 |
| R1 (every root in S3, us-east-1) | | TC01, TC04, TC10, TC11 |
| Network and access (no IAM users / public) | | TC34, TC45 |

## Questions for the story

1. **Bucket name (AC1, AC7a).** FND-3 scoped the engineering role's S3 access to `abc-bank-offers-platform`. Must the state bucket have that exact name? If so, the tests will assert it (TC01, TC30 would otherwise fail). What should happen if the name is taken?
2. **Which roles must be denied (AC7a, TC32, TC33).** "Any other role in the account" is tested by enumerating `list-roles` at test time (TC32). Must roles created by the engineering role under the FND-3 permissions boundary also be denied by the bucket policy? If yes, TC33 needs such a role to exist: may the test create (and delete) one, or does one already exist to point at?
3. **Encryption type (AC6, TC24, TC25).** "AWS-managed S3 key" can mean SSE-S3 (`AES256`) or SSE-KMS with `aws/s3` (`aws:kms`). Which value must `get-bucket-encryption` show? As written, AC6 passes on any new bucket because SSE-S3 is the S3 default.
4. **Version retention and deletion (AC4, TC18).** Must earlier state versions be kept indefinitely, or may a lifecycle rule expire them after some period? May the engineering role delete object versions (`s3:DeleteObjectVersion`), which would remove the history R3 relies on? Should that be simulated as denied?
5. **Restore procedure (R3, TC16).** R3's purpose is restoring a damaged state. Should `infra/README.md` document the restore steps? TC16 exercises a restore whether or not it is documented.
6. **Which role runs the real-AWS tests.** Should AC2, AC3, AC4 and AC8 run as the engineering role (which would also prove its real access) or the administrator? AC1 presumably runs as the administrator.
7. **AC1 repeatability.** "From an empty ABC Bank account" can only be observed once, the first time the bootstrap is applied. Is a recorded log of that first run acceptable evidence, with TC03 (re-run gives no changes) as the repeatable check afterwards?
8. **ListBucket and other actions (AC7a, TC35).** AC7a names only `s3:GetObject` and `s3:PutObject`. Terraform's S3 backend also needs `s3:ListBucket` (and `s3:DeleteObject` for a lock file, if the design uses S3-native locking). Should those be asserted as allowed for admin and engineering, and denied for others?
9. **Secrets in state.** Later roots (ABC-6, RDS) may write passwords to state. Is that allowed in this bucket? If not, should a check exist (out of scope for this story's tests, but it affects how strict TC32 must be)?
10. **AC3 vs R2.** R2 allows the second run to "wait or fail"; AC3 requires a failure. The tests use `-lock-timeout=0` to get a deterministic failure. Confirm this is the intended check.
11. **AC8a is a PR-text check.** It cannot be verified by pytest before the PR exists, so TC39 is manual (reviewer). TC40 gives a measurable backing figure. Is that acceptable?
12. **Story header vs review.** The story header shows readiness 96/100, but `docs/stories/ABC-3/story-review.md` shows 83 with Q1 to Q4 unanswered, and the story text does not reflect answers to them. Were they answered somewhere the tests should follow?
