# HMS 2.0 — 30 November 2026 live AWS acceptance evidence

**Status: CONDITIONALLY READY FOR FURTHER REVIEW; NOT READY FOR TERRAFORM APPLY, PROVISIONING, STOP OR RETIREMENT.**

**Source/provenance:** This file summarizes the **user-provided Codex live AWS acceptance report** dated 30 Nov 2026 UTC. The report says checks were performed through an `hf-dev` SSO session, but this GitHub-connected ChatGPT session **did not access AWS or independently verify the underlying API output**. GitHub PR/CI results below were independently checked through GitHub. Obtain source evidence from the authorized operator and reconfirm timestamps before any AWS change.

## Verified by the GitHub connector (not AWS)

- [PR #143](https://github.com/janisyed18/hms-2.0/pull/143) at `766031156bdc995d9ebeff7ced2c1ff9da28d655`: draft, unmerged.
- [Full CI run 46284468756](https://github.com/janisyed18/hms-2.0/actions/runs/46284468756): **7/7 successful**.
- [AWS Runtime validation 46284468704](https://github.com/janisyed18/hms-2.0/actions/runs/46284468704): success.
- [AWS Dev Foundation validation 46284468765](https://github.com/janisyed18/hms-2.0/actions/runs/46284468765): success.
- These green actions verify code/static behavior, **not live AWS acceptance**. Subsequent PR commits need fresh exact-head CI.

## Operator-reported AWS live evidence (independent revalidation required)

| Area | Reported observation | Disposition |
| --- | --- | --- |
| Identity | Account `558215002582`, region `ap-southeast-2`, role `AWSReservedSSO_AdministratorAccess` | Reported PASS for identity; **not** approval to apply as administrator |
| Existing ECS | `hms-dev` active; API 1/1 (`hms-dev-api:12`); worker 1/1 (`hms-dev-worker:11`); Beat 1/1 (`hms-dev-beat:11`); signer 1/1 (`hms-dev-certificate-engine:3`) | Reported PASS |
| Task allocation | All services `propagateTags=NONE`; ECS managed tags disabled; running tasks untagged | **P1 cost attribution gap** |
| RDS | `hms-dev-postgres`, encrypted, private, `db.t4g.micro`, 20 GiB, seven-day retention; no **manual** snapshots found | Reported PASS for availability; manual snapshot absence **does not imply automatic backups missing** |
| Redis | `hms-dev-redis`, Redis 7.1, one `cache.t4g.micro` node | Reported PASS |
| Delivery/network | ALB active, staff+inspector CloudFront deployed; VPC no NAT; ECS assigns public IP through IGW and SG restricts inbound | Reported running; **network-exposure review** before future changes |
| On-demand | New EC2 **absent**, lifecycle DynamoDB table **absent** | NOT PROVISIONED, not a failure of a live host |
| IAM | Existing deploy/Terraform roles and GitHub OIDC provider present | Trust metadata reported, future plan role still needs scoped review |
| Backups | S3 encryption/versioning metadata observed in preceding audits, no actual restore attestation | **Recovery BLOCKED** |

## Cost evidence, not project savings

| Period | Cost Explorer amount | Scope |
| --- | --- | --- |
| October 2026 (complete) | Approximately **USD 130.22** | **Entire account**; not HMS-only |
| November 2026 as of 30 Nov UTC | Approximately **USD 158.91** | **Account-wide month-to-date**; estimated/incomplete |

Representative October account-wide components reported: ECS $42.58,
RDS $21.58, ELB $18.75, ElastiCache $17.86, VPC $15.25 and tax $11.84.
Do not sum these into an HMS-only bill. The Project-tagged cost may exclude
untagged Fargate tasks and shared services. **No actual savings proven.**

Do not activate billing tags, change ECS service `propagateTags`, or modify
running tasks during the read-only investigation. Cost scenarios at 20, 80,
160 and 730 operating hours require independently reviewed Sydney pricing,
the signer, storage, IPv4, remaining legacy/shared costs and taxes.

## 30 Nov plan-input candidate evidence (operator-reported, unapproved)

The latest operator-supplied read-only audit identifies:

| Input | Candidate / observed | Disposition |
| --- | --- | --- |
| Expected AWS account | `558215002582` | Operator-reported identity PASS; must be rechecked for any planning session |
| Region | `ap-southeast-2` | Confirmed configured region |
| VPC | `vpc-018d4f61470d39e82` | Operator-reported existing Dev VPC; validate ownership at plan time |
| Public subnet option A | `subnet-0038af352dd291e41` in `ap-southeast-2b` | Routed to IGW, maps public IPs for launch by default; **not yet selected** |
| Public subnet option B | `subnet-0ebfd4a2b3901fcca` in `ap-southeast-2a` | Routed to IGW, maps public IPs for launch by default; **not yet selected** |
| Amazon Linux 2023 x86_64 candidates | `ami-00661ea457b6438b0`, `ami-07300d93018670078`, `ami-0df4a32278e014e45` | IDs only; **none approved** until ownership, architecture, ENA, boot, release, SSM and AMI lifecycle verified |
| CloudFront managed prefix list | `pl-b8a742d1`; 52 current entries per audit | AWS **quota weight is 55**, not 52 entries; one inbound 443 list reference consumes 55 of 60 ingress quota units, leaving 5 |
| Security-group per-direction quota | 60 reported | **Design arithmetic PASS** for one prefix-list ingress; re-check account SG counts/quota before approved plan |
| Existing backend | S3 state bucket and DynamoDB `hms-dev-terraform-locks` active | Existence PASS by operator report, narrowly scoped role and trusted state/lock procedure not verified |
| AWS audit identity | `AWSReservedSSO_AdministratorAccess` | Suitable evidence of audit access; **not an acceptable plan/apply authorization** |

**Provider/route nuance:** The existing subnets may automatically map public
IPs to *other* instances, but the proposed EC2 resource explicitly sets
`associate_public_ip_address = false`. It separately provisions an Elastic
IP and associates it with the instance; plan and post-provision validation
must confirm effective outbound routes, SSM/ECR reachability, EIP attachment,
and no direct SSH/API/DB ingress. Ingress from the CloudFront prefix list
accepts **CloudFront origins generally**, not exclusively this application's
distribution; origin authentication and direct-origin bypass protections
must be tested before any traffic switch.

AWS prefix-list quota source:
https://docs.aws.amazon.com/vpc/latest/userguide/working-with-aws-managed-prefix-lists.html
Its published prefix-list **weight is 55** and the default SG quota is 60,
independent of the list's currently returned entry count. This is a
design-level confirmation, **not** proof that the uncreated SG is already
accepted by EC2.

**Plan inputs are NOT APPROVED.** No Terraform plan, init, lock, AWS write,
GitHub merge, EC2 provisioning or migration is authorized by this file.

## Exactly what blocks a trusted Terraform plan

1. Reconfirm account `558215002582` and choose a specifically scoped
   Terraform **plan** role with reviewed S3 state *read* and locking strategy;
   do not assume AdministratorAccess is an acceptable deployment identity.
2. Record the reviewed `ami-...` as an actual supported x86_64 AL2023 AMI,
   region, owner, boot and instance-family compatibility.
3. Record live `vpc-...` and `subnet-...` IDs in a **private/uncommitted**
   tfvars file. Verify ownership, AZ, route, outbound connectivity for
   ECR/SSM, EC2 reachability and security group quotas.
4. Check the managed CloudFront origin-facing prefix-list weight against
   security-group rule quotas, and validate HTTPS origin/certificate design.
5. Verify separate remote state key, encryption, versioning, backend/locking
   permissions and protection from existing Dev state mutation. Treat
   Terraform init/refresh and lock writes as requiring separate review.
6. Review the exact planned source commit, trusted `tfvars`, estimated
   billable EC2/EBS/IPv4 costs and immutable binary plan provenance.
7. Run local offline `terraform_plan_guard.py` **only** on privately
   inspected plan JSON. A clean structural scan **still returns exit 3
   (NO-GO)** and is not permission to apply.

Never commit plan/state JSON or real tfvars containing sensitive data.

## Backup and retirement hold

- Existing Dev Terraform sets `skip_final_snapshot = true` on RDS.
  **Do not destroy the old RDS.** A separately approved safe retirement
  design must require a final encrypted snapshot, verified restore, retention
  and rollback. Changing this Terraform parameter alone is not evidence of
  an existing snapshot.
- Global write fences, complete Celery/Redis/outbox drain, signer new-work
  admission block, trusted SSM host attestations, verified S3 version/checksum,
  data-level integrity restoration and two EC2 stop/start rehearsals remain
  **unproven**. No stop role or automated timer should be enabled.
- Application deployment, DNS/CloudFront switch and legacy retirement
  require **distinct explicit GO** decisions after live acceptance.

## Next operator evidence bundle (sanitized)

Supply timestamped read-only results for AMI metadata, VPC/subnet/route
configuration, CloudFront prefix-list weight and quota, IAM/OIDC plan identity,
state backend and lock access design, tagged/untagged cost reconciliation
and current Sydney price assumptions. Once a plan is separately authorized,
supply only a **sanitized counts/addresses/review summary** and provenance
of the untouched binary plan; never publish raw plan/state or credentials.

**Decision: NO-GO for apply, on-demand provisioning, stop automation,
traffic cutover, and existing infrastructure retirement.**
