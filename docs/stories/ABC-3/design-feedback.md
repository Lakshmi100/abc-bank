# Design feedback: ABC-3

## Round 1 (2026-12-02): approved

Human decision at the design gate:

> Yes approve the ABC-3 design with the 5 recommended answers

The owner also asked for an explanation of S3-native locking and the TLS-only
bucket rule before approving. Both stay exactly as designed.

Decisions applied (these answer story-review Q1–Q4 and the AC1 gap from the
conflict check):

- **Q1, bucket name:** `abc-bank-offers-platform`, matching FND-3's existing
  grant. If the name is taken, stop and reopen FND-3. Never choose another name
  in ABC-3 alone.
- **Q2, denied roles:** the bucket policy denies every principal except the
  Administrator SSO role, the ABCBankEngineering SSO role and
  `OrganizationAccountAccessRole`. That includes roles under `/eng/` with the
  engineering permissions boundary, roles at `/`, service-linked roles and the
  account root user.
- **Q3, encryption:** SSE-S3 (`AES256`). AC6 expects `AES256` exactly.
  Switching to the customer-managed key comes after ABC-4.
- **Q4, secrets in state:** not allowed. Later roots keep secrets out of state
  (for example RDS-managed master passwords), and `infra/README.md`
  "State rules" records this.
- **AC1, a one-off first run:** the evidence is the first-run log in the PR,
  plus a re-run `terraform plan -detailed-exitcode` in `infra/bootstrap/`
  showing no changes (test-plan TC03) as the repeatable check.

Conflict-check outcomes, also approved:

- **Test location:** use the design's paths (`infra/tests/`,
  `infra/tests/fixtures/state_probe/`), not `infra/bootstrap/tests/`.
- **AC7a breadth:** keep both approaches. The design's two probe roles (one
  under `/eng/` with the boundary, one at `/` without) must be denied, and the
  test plan's sweep of every role in the account (TC32) must also be denied,
  apart from the three allowed roles. Service-linked roles are now expected to
  be denied too, since the design is stricter than the story here. Also assert
  `s3:ListBucket` (TC35).
- **The test plan's extra cases stay:** wrong-region init fails (TC07), a real
  restore from an earlier version as admin (TC16), no stale lock left (TC14),
  object-level encryption (TC25), and the bootstrap re-run plan shows no
  changes (TC03).
- **AC3:** checked with Terraform's default `-lock-timeout=0` (an immediate
  failure), as both documents already assume.
- **AC8a:** a manual check of the PR text, backed by the storage-size figure
  (TC40).
- **Fixture details:** follow the design (`terraform_data` with a
  `local-exec` sleep), not `time_sleep`.
