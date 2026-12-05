# Design feedback: ABC-4

## Round 1 (2026-12-03): approved

Human decision at the design gate:

> Approved

This accepts the answers recommended at the gate:

1. **Alias:** exactly `abc-bank-kms-key`, because FND-3's permissions only work
   with that name.
2. **Evidence for AC4 and AC4c:** the simulator alone is not enough. The tests
   also check the live key policy and the grants on the key.
3. **Lookup by alias (AC7):** must work as the engineering role, without
   changing FND-3 (`data "aws_kms_key"`, not `aws_kms_alias`).
4. **"(through grants)" in requirement 3:** not a literal rule. RDS, Secrets
   Manager and DMS act only for a principal in the ABC Bank account, each by its
   own method (design 3.3).
5. **`terraform destroy` in the key's own root:** refused, as for the state bucket.
6. **ABC-6's plan check in this root:** must run as administrator. ABC-6 is
   corrected before it is built; nothing changes in ABC-4.
7. **Terraform root:** the key shares `infra/foundation/` with ABC-5's network.

Conflict-check outcomes, also approved:

- **Policy simulator:** use the design's method (3.5), not the test plan's.
  Simulate without a resource policy. Only AC4 is run a second time with the key
  policy, as the story words it; if that run returns `allowed` or an error,
  report it, don't work around it.
- **Coverage:** keep both sets of checks: the test plan's cases and the extra
  checks in design 3.5 and 3.6.

Fact checked by the orchestrator (test-plan question 7): FND-3 grants the
engineering role `logs:*` and `secretsmanager:*`, so it may create the test
secret and log groups under any name.

## Round 2 (after the real-AWS run): AC4's simulator check

`make test-aws` gave 78 passed and 1 failed. The failure is AC4's second run,
which passes the key policy to the policy simulator as a resource policy:

- The simulator rejects the live key policy, because its statements say
  `Resource: "*"`, as key policies normally do.
- With the key's ARN in place of `"*"`, it reports the engineering role as
  allowed to delete, disable and change the key. That is wrong: it treats AWS's
  standard account statement as granting access to every role.
- Proof: it also reports `kms:GetKeyPolicy`, `kms:GetKeyRotationStatus` and
  `kms:ListResourceTags` as allowed. AWS refuses all three live, "because no
  identity-based policy allows" them.

Human decision, asked whether to replace the check with live read-only checks:

> Yes, replace it

So the test that simulates with the key policy is replaced by live read-only
calls as the engineering role, which must be refused. The other AC4 checks stay.
The PR lists this as a deviation from AC4's wording.
