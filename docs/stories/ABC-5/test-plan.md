# Test plan: ABC-5 Private network for the ABC Bank account

Written from the story only, independently of the design. `story-review.md` was
also read; its "Nice to know" notes shaped Q1, Q5 and Q6 below.

## How these tests run

Framework and location: pytest in `infra/tests/`, next to the ABC-3 and ABC-4
tests. ABC-3 and ABC-4 each number their cases from TC01, so ABC-5's tests go in
their own files (for example `test_network_config.py`, `test_network_aws.py`,
`test_network_manual.py`), and each test name carries its case ID
(`test_tc04_no_route_to_an_internet_or_nat_gateway`).

**Runs** column:

| Value | Meaning |
|---|---|
| offline | No credentials. Part of `make test` and `make lint`. |
| real AWS | Marked `aws`, so skipped unless `ABC_RUN_AWS_TESTS=1` (`make test-aws`). Read-only unless the case says "creates". |
| simulator | Marked `aws`. Calls only the IAM policy simulator and read-only lookups. (No ABC-5 case needs it; see the note under AC3.) |
| manual | Checked by the reviewer against the PR. Recorded as a skipped test with the reason, as in `test_manual_checks.py` and `test_kms_key_manual.py`. |

**Roles:** "admin" is the `fnd-abc-bank-admin` profile (Administrator);
"engineering" is `fnd-abc-bank-engineering` (ABCBankEngineering). Read-only
describe calls run as admin unless the case says otherwise. Tests find the VPC
and subnets by the name or tag the design gives (the same lookup AC7 checks) and
never hard-code an ID.

**Safety rules for every case:**

- No test deletes, modifies, re-tags, or changes the rules, routes, associations
  or policy of the VPC, its subnets, route tables, network ACL, default security
  group, the S3 gateway endpoint, the ABC-4 KMS key or its alias, as any role. A
  call expected to be denied is still not made.
- No test runs `terraform apply` or `terraform destroy` in the network's root or
  in `infra/foundation/`. `terraform plan` and `terraform state list` there are
  read-only and allowed.
- Deleting the default VPC is a one-off build step done before the tests, not
  something a test does. No test creates a default VPC either (no
  `create-default-vpc`, no `aws_default_vpc`).
- Anything a test creates (probe root and its local state, a DB subnet group, a
  DMS replication subnet group, the Lambda probe with its role, security group
  and test bucket) carries the four cost tags where AWS supports them and is
  removed by fixture teardown even if the test fails. None of it is billed by
  the hour. The Lambda probe's network interfaces can take several minutes to be
  released after the function is deleted; teardown waits for them before
  deleting the probe's security group.
- TC53 snapshots the network and the key before and after the whole run and
  fails on any difference, so a test that breaks these rules is caught.

## Cases

| ID | Covers (AC #) | Type | Runs | Scenario | Expected result |
|----|---------------|------|------|----------|-----------------|
| TC01 | AC1, R1 | positive | real AWS | Look the VPC up by its name/tag; `describe-subnets` filtered on its VPC ID. | Exactly one VPC matches, in `us-east-1`, `State` `available`, `IsDefault` `false`. At least two subnets, all `available`, in at least two different Availability Zones. |
| TC02 | AC1, R1, Network constraint | boundary | real AWS | Compare the subnets the private-subnet tag/name selects with every subnet in the VPC. | They are the same set: the VPC has no subnet that is not a private subnet (no public subnets). |
| TC03 | AC1, R1 | positive | real AWS (creates a DB subnet group) | As admin, create a uniquely named, tagged RDS DB subnet group from the private subnets, read it back, then delete it. | Creation succeeds (RDS accepts the subnets and their Availability Zones), `SubnetGroupStatus` is `Complete`, and the group is gone after deletion. |
| TC04 | AC1, R1, Downstream constraint | positive | real AWS (creates a DMS replication subnet group) | As admin, create a uniquely named, tagged DMS replication subnet group from the private subnets, read it back, then delete it. If the account has no `dms-vpc-role`, skip with that reason (Q7); the test does not create the role. | Creation succeeds, `SubnetGroupStatus` is `Complete`, and the group is gone after deletion. |
| TC05 | AC2, R3 | negative | real AWS | `describe-route-tables` for every route table in the VPC, including the main one. | No route has a `GatewayId` starting `igw-` or `vgw-`, an `EgressOnlyInternetGatewayId`, a `NatGatewayId`, an `InstanceId`, a `TransitGatewayId` or a `VpcPeeringConnectionId`. The only routes are `local` and the S3 prefix-list route. No route to `0.0.0.0/0` or `::/0`. |
| TC06 | AC2 | boundary | real AWS | For each private subnet, find the route table it uses: its explicit association, or the main route table if it has none. | Every subnet resolves to a route table, and each of those tables passes TC05. |
| TC07 | AC2 | negative | real AWS | `describe-nat-gateways --filter Name=vpc-id,Values=<vpc>`. | Returns none, in any state (Q4). |
| TC08 | AC2, AC3a, AC6, Network constraint | negative | offline | Scan all Terraform under `infra/`. | No `aws_nat_gateway`, `aws_internet_gateway`, `aws_internet_gateway_attachment`, `aws_egress_only_internet_gateway`, `aws_eip`, `aws_vpn_gateway`, `aws_ec2_transit_gateway_vpc_attachment`, or `aws_route`/inline route with `0.0.0.0/0` or `::/0`. |
| TC09 | AC3, R2 | positive | real AWS | `describe-vpc-endpoints` filtered on the VPC. | Exactly one S3 endpoint: `VpcEndpointType` `Gateway`, `ServiceName` `com.amazonaws.us-east-1.s3`, `State` `available`. Its `RouteTableIds` include every route table found in TC06. |
| TC10 | AC3, R2 | positive | real AWS | Read the routes of each route table from TC06. | Each has a route whose destination is the S3 prefix list for `us-east-1` and whose target is the endpoint from TC09. |
| TC11 | AC3, R2 | positive | real AWS | Parse the endpoint's `PolicyDocument`. Read the organization ID with `organizations describe-organization`. | An `Allow` statement allows S3 on resources whose `aws:ResourceOrgID` equals this organization's ID, with `StringEquals` (not `...IfExists`, not a wildcard `StringLike`). |
| TC12 | AC3, R2 | negative | real AWS | Check every `Allow` statement in the endpoint policy. | Each is either the organization statement from TC11 or lists only the AWS-owned buckets the design names. No `Allow` on `"*"` or `arn:aws:s3:::*` without the organization condition. No `NotResource`, `NotAction` or `NotPrincipal`. No condition operator that also passes when the key is missing. |
| TC13 | AC3, R2 | positive | real AWS | Collect the bucket names in the policy's AWS-owned statements (from both bucket and object ARNs). | The set equals exactly the list the design gives for AL2023 repositories and SSM Agent: none missing, none extra. |
| TC14 | AC3, R2 | negative | real AWS | Check the AWS-owned bucket names from TC13. | None is an Amazon Linux 2 repository bucket. Each is the `us-east-1` bucket (no other region). None uses a wildcard broader than the bucket name AWS documents. |
| TC15 | AC3, R2 | positive | manual | Reviewer opens the AWS documentation page the design cites for each AWS-owned bucket. | Each bucket name appears on its cited page, for `us-east-1`, under AL2023 package repositories or SSM Agent. No bucket lacks a citation. |
| TC16 | AC3, R2 | positive | real AWS (creates a Lambda probe, its role and security group, and a test bucket) | As admin, create a tagged test bucket in the ABC Bank account with one object. Run a Lambda function in the private subnets, with its own security group allowing HTTPS out only, that reads the object. | The read succeeds through the endpoint: an organization bucket is reachable from the private subnets (Q2). |
| TC17 | AC3, R2 | negative | real AWS (same probe as TC16) | From the probe, read a publicly readable object in a bucket outside the organization, in `us-east-1`. Control: read the same object from the test runner, outside the VPC. | Inside the VPC the read is refused with `AccessDenied` from the endpoint policy. The control read succeeds, so the refusal comes from the endpoint, not the bucket. |
| TC18 | AC3, R2 | positive | real AWS (same probe as TC16) | From the probe, read one publicly readable object from each AWS-owned bucket the design names, where the design gives such an object. | Each read succeeds. Buckets for which the design gives no readable object are listed in the test output. |
| TC19 | AC2, R3 | negative | real AWS (same probe as TC16) | From the probe, open an HTTPS connection to a public internet host and to S3 in another region (`s3.us-west-2.amazonaws.com`). | Both time out or fail to connect: nothing in the private subnets reaches the internet. |
| TC20 | AC3a, R3 | negative | real AWS | `describe-internet-gateways --filters Name=attachment.vpc-id,Values=<vpc>` and `describe-egress-only-internet-gateways`. | No internet gateway or egress-only internet gateway is attached to the VPC. |
| TC21 | AC3a, R3 | boundary | real AWS | Read the VPC's other ways out: virtual private gateways, transit gateway attachments, and VPC peering connections for the VPC. | None. |
| TC22 | AC3a, R3 | negative | real AWS | `describe-network-interfaces` and `describe-addresses` for the VPC, after TC16 to TC19's teardown. | No network interface has a public IP, and no Elastic IP is associated with anything in the VPC: nothing in it can be reached from the internet. |
| TC23 | AC3b, R3a | positive | real AWS | Find the VPC's `default` security group; `describe-security-group-rules --filters Name=group-id,Values=<sg>`. | `IpPermissions` and `IpPermissionsEgress` are both empty (IPv4 and IPv6), and the rules call returns no rules. |
| TC24 | AC3c, R3b | positive | real AWS | `describe-subnets` for each private subnet, after TC16 to TC19's teardown. | `AvailableIpAddressCount` is at least 200 in each. |
| TC25 | AC3c, R3b | boundary | offline | Read each private subnet's CIDR in Terraform, resolving variable defaults. | Each prefix is `/24` or larger (256 addresses less AWS's 5 reserved = 251 ≥ 200); a `/25` (123 usable) fails. |
| TC26 | AC3d, R3c | positive | real AWS | `describe-vpcs --filters Name=is-default,Values=true` in `us-east-1`, as admin and as engineering. | Both return no VPC. |
| TC27 | AC3d, R3c | boundary | real AWS | `describe-subnets --filters Name=default-for-az,Values=true` in `us-east-1`. | Returns no subnet. |
| TC28 | AC3d, R3c | negative | offline | Scan all Terraform under `infra/` and all test code under `infra/tests/`. | No `aws_default_vpc` or `aws_default_subnet` (the provider creates a default VPC if one is missing), and no test calls `create_default_vpc` or `create_default_subnet`. |
| TC29 | AC3d, R3c | positive | manual | Reviewer reads the PR and `run-log.md`. | The one-off deletion of the default VPC is recorded: when, by which role, and what was removed with it (its subnets and internet gateway). |
| TC30 | AC4, R3 | negative | real AWS | `describe-subnets` for every subnet in the VPC. | `MapPublicIpOnLaunch` is `false` for each. `AssignIpv6AddressOnCreation` and `MapCustomerOwnedIpOnLaunch` are also `false`. |
| TC31 | AC4 | negative | offline | Scan all Terraform under `infra/`. | No `map_public_ip_on_launch = true` and no `assign_ipv6_address_on_creation = true`. |
| TC32 | AC5, Tagging | positive | real AWS | Resource Groups Tagging API `get-resources` in `us-east-1` with the four tag filters. | The result includes the VPC, every subnet, every route table from TC06, and the S3 endpoint. |
| TC33 | AC5, Tagging | negative | real AWS | Read the tags of every network resource in the VPC: the VPC, subnets, all route tables (main included), the default security group, the default network ACL, and the endpoint (Q1). | Each has `data-product=abc-bank`, `environment=dev`, `owner=Lakshmi100`, `cost-center=offers-platform-portfolio`, matching case exactly. A resource missing any is named in the failure. |
| TC34 | AC6, R5, Cost | negative | real AWS | `terraform state list` (read-only, as admin) in the network's root; map each resource type to an allow-list of types that are not billed by the hour (VPC, subnet, route table and its routes and associations, default security group, default network ACL, default route table, Gateway VPC endpoint and its route table associations). | Every type is in the allow-list. No `aws_vpc_endpoint` of type `Interface`, no NAT gateway, Elastic IP, instance, load balancer, transit gateway or VPN resource. |
| TC35 | AC6, R5 | boundary | real AWS | `describe-network-interfaces --filters Name=vpc-id,Values=<vpc>` after TC16 to TC19's teardown. | None: a gateway endpoint has no network interface, so any interface here points to a resource billed by the hour. |
| TC36 | AC6 | positive | manual | Reviewer reads the PR. | It lists each resource type the story creates, with its AWS pricing (link or quoted line), and none is billed by the hour. |
| TC37 | AC7, R4 | positive | real AWS (creates probe state, local) | As engineering, `init` and `plan` a throwaway probe root (like ABC-4's `fixtures/key_lookup`, local state) that looks up the VPC and the private subnets by name or tag and outputs their IDs. The root manages at most a `terraform_data` resource. | Plan exits 0. The VPC ID equals TC01's, and the subnet IDs equal TC02's set (at least two) (Q6). |
| TC38 | AC7, R4 | positive | real AWS | Same plan as admin. | Exits 0 with the same IDs. |
| TC39 | AC7, R4 | negative | real AWS | Plan the probe root with a VPC name/tag that does not exist, then with a subnet tag that matches nothing. | Both plans fail with an error that names the lookup. A lookup that finds no subnets must not pass with an empty list. |
| TC40 | AC7, R4 | boundary | real AWS | Count VPCs in the account matching the lookup name/tag, and subnets matching the private-subnet tag outside this VPC. | Exactly one VPC; no matching subnets in any other VPC, so the lookup cannot pick the wrong network. |
| TC41 | AC7, R4 | negative | offline | Scan all Terraform under `infra/`, fixtures included. | No hard-coded `vpc-`, `subnet-`, `rtb-`, `vpce-`, `sg-`, `acl-` or `pl-` ID, and no account ID. |
| TC42 | AC8, R5 | positive | real AWS (applies and destroys only the probe root) | Snapshot the VPC, subnets, route tables (routes and associations), endpoint (policy and route tables) and default security group. As engineering, apply TC37's probe root; run `plan -destroy`, save it, stop unless it deletes only the `terraform_data` resource; apply the saved plan. | Destroy exits 0. A second snapshot equals the first: the VPC, subnets and endpoint are in place and unchanged. |
| TC43 | AC8, R5 | regression | offline | Scan every root under `infra/`. | Exactly one root declares the VPC, subnets, route tables and endpoint as resources. It is a long-lived root, not a session root or a test fixture. Fixtures and session roots only read them with data sources. |
| TC44 | AC8, R5, AGENTS.md (long-lived roots) | regression | real AWS | As admin, `terraform plan -detailed-exitcode` in the network's root after apply. | Exit 0: no changes. This also shows the default security group's empty rules and the endpoint policy are held by Terraform as applied. |
| TC45 | AC8a, R5 | positive | manual | Reviewer reads the PR. | It states the network's monthly cost as $0, because no resource here is billed. |
| TC46 | AC8b, ABC-4 | regression | real AWS | As admin, `describe-key` on `alias/abc-bank-kms-key`; read the S3 endpoint's `CreationTimestamp`. | `KeyState` `Enabled`, `KeyManager` `CUSTOMER`, no `DeletionDate`. The SHA-256 of the `KeyId` equals the one recorded before this story's apply (Q3; the ID itself is not published), and the key's `CreationDate` is earlier than the endpoint's `CreationTimestamp`, so the key was not replaced. |
| TC47 | AC8b, ABC-4 | regression | real AWS | As admin, `list-aliases`. | Exactly one `alias/abc-bank-kms-key`, and its `TargetKeyId` is the key from TC46. |
| TC48 | AC8b, ABC-4 | regression | real AWS | As admin, `terraform plan -detailed-exitcode` in `infra/foundation/`. | Exit 0: no changes. |
| TC49 | AC8b, ABC-4 | regression | real AWS | As admin, `terraform state list` in `infra/foundation/` (read-only). | The key and alias are still at the same resource addresses as on `main`; no `moved`, `removed` or `import` block in the branch touches them. |
| TC50 | AC8b, ABC-4 | regression | offline | `git diff main -- infra/foundation/kms.tf` and ABC-4's offline tests (`test_kms_key_config.py`) unchanged. | `kms.tf` has no changes; ABC-4's offline tests pass without being edited or weakened: one root declares the key and alias, alias points at it, 30-day deletion window, no hard-coded key ID. |
| TC51 | AC8b, ABC-4, ABC-3 | regression | real AWS | Run ABC-3's and ABC-4's `aws` tests together with ABC-5's (`make test-aws`). | All pass: engineering still encrypts and decrypts with the key, rotation is on, the key policy and state access are unchanged, and the test sets do not interfere. |
| TC52 | AC9 | positive | offline | `terraform fmt -check -recursive`; `init -backend=false` and `validate` in every root, including any new one; `make test` and `make lint` with no AWS credentials and `ABC_RUN_AWS_TESTS` unset. | All exit 0; `make test` validates the network root; every ABC-5 `aws` test is skipped. |
| TC53 | – (ABC-3, ABC-4) | regression | offline | Run ABC-3's offline tests (`test_terraform_config.py`) with the new root and fixtures present. | All pass without being edited: S3 backend with lockfile and encryption, one state key per root following its path, version pins, cost tags as provider `default_tags` with the four exact values, no resource setting its own tags, documented variables and outputs, no account IDs, no state or `.tfvars` tracked. |
| TC54 | – (ABC-3) | regression | real AWS | As admin, `terraform plan -detailed-exitcode` in `infra/bootstrap/`; `head-object` on the network root's state object. | Plan exit 0. The network root's state object exists under its own key and is encrypted `AES256`, like the other roots' state. |
| TC55 | AC3, AC3c, AC8, safety | regression | real AWS (cleanup) | Before the first ABC-5 `aws` test and after the last teardown, snapshot the VPC, subnets (including `AvailableIpAddressCount`), route tables, endpoint, default security group, default network ACL, the key and the alias. Then look for everything ABC-5's tests created. | The two snapshots are identical. No test bucket, Lambda function, role, security group, network interface, DB subnet group, DMS replication subnet group or probe state is left. |

Types: positive, negative, boundary, regression.

Note on the simulator: an S3 gateway endpoint policy cannot be evaluated by the
IAM policy simulator, so AC3 is checked by reading the policy (TC11 to TC14)
and by the in-subnet probe (TC16 to TC19), not with the simulator.

## Acceptance criteria coverage

| AC # | Criterion | Cases |
|------|-----------|-------|
| AC1 | At least two private subnets in two or more AZs | TC01, TC02, TC03, TC04 |
| AC2 | No route to an internet or NAT gateway; no NAT gateways | TC05, TC06, TC07, TC08, TC19 |
| AC3 | S3 gateway endpoint on the private route tables; policy limited to the org plus the design's AWS-owned buckets | TC09, TC10, TC11, TC12, TC13, TC14, TC15, TC16, TC17, TC18, TC55 |
| AC3a | No internet gateway attached | TC08, TC20, TC21, TC22 |
| AC3b | Default security group has no rules | TC23, TC44 |
| AC3c | At least 200 free IPs per private subnet | TC24, TC25, TC55 |
| AC3d | No default VPC in `us-east-1` | TC26, TC27, TC28, TC29 |
| AC4 | No subnet maps public IPs on launch | TC30, TC31 |
| AC5 | Four cost tags on every resource | TC32, TC33, TC53 |
| AC6 | Nothing billed by the hour | TC08, TC34, TC35, TC36 |
| AC7 | Lookup by name or tag plans as ABCBankEngineering | TC37, TC38, TC39, TC40, TC41 |
| AC8 | Destroying a session root leaves the network in place | TC42, TC43, TC44, TC55 |
| AC8a | PR states $0 monthly cost | TC45 |
| AC8b | KMS key and alias unchanged; foundation plan shows no changes | TC46, TC47, TC48, TC49, TC50, TC51 |
| AC9 | `fmt -check` and `validate` pass | TC52 |

## Questions for the story

Each question gives the assumption the plan uses until it is answered.

1. **Do AWS-created defaults count as "resources the story creates" for AC5?**
   The main route table, default network ACL and default security group come
   with the VPC. Assumed: yes, all must carry the four tags (TC33).
2. **Is a behavioural test from inside the private subnets wanted for AC3 and
   R3?** AC3 reads as a check of the policy text. TC16 to TC19 create a Lambda
   function, a role, a security group and a test bucket for a few minutes (not
   billed by the hour; cost is cents). Assumed: yes. If not, they become manual
   and AC3 rests on TC11 to TC15.
3. **"Same key ARN" in AC8b: compared with what?** A test that runs after apply
   has no "before". Assumed: the build step records the SHA-256 of the key's `KeyId`
   (not the ARN or ID) in `first-run.log` before the apply, TC46 compares with it, and also checks the key is older than
   the endpoint.
4. **Does AC2's "returns none" include NAT gateways in the `deleted` state?**
   AWS lists deleted ones for about an hour. Assumed: none in any state, since
   none should ever have existed.
5. **How is a subnet identified as "private"?** The story does not say.
   Assumed: by a name or tag the design gives, and every subnet in the VPC is
   private (TC02).
6. **Can ABCBankEngineering describe VPCs and subnets?** The story review says
   FND-3 gives that role no VPC, subnet or route actions. AC7 needs read access
   (`ec2:DescribeVpcs`, `ec2:DescribeSubnets`). Assumed: it has read access; if
   TC37 is refused, that is reported as a finding, not worked around with admin.
7. **Must AC1's "subnet requirements of DMS" be proven by creating a DMS
   replication subnet group?** That needs the `dms-vpc-role` service role, which
   may not exist yet and is not in scope. Assumed: TC04 runs if the role exists,
   otherwise it is skipped with that reason and TC01 covers the two-AZ rule.
8. **Which S3 actions may the endpoint allow?** The story limits buckets, not
   actions. Assumed: any action on organization buckets, and only read actions
   on the AWS-owned buckets; TC12 flags write actions on AWS-owned buckets.
9. **IPv6.** The story is silent. Assumed: the VPC has no IPv6 routes out;
   TC05, TC20 and TC30 check `::/0`, egress-only gateways and IPv6 address
   assignment anyway.
