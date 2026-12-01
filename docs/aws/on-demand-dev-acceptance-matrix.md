# HMS 2.0 On-Demand AWS Dev — Acceptance and Evidence Matrix

**Scope:** synthetic-only Dev infrastructure, `janisyed18/hms-2.0`, draft PR #143.  
**Status:** Code preparation and credential-free validation; **not approved for
AWS apply, traffic switching, stop automation, production data, or retirement**.

A green GitHub Actions run demonstrates tests and static checks only. Do not
convert synthetic unit-test fixtures, operator-authored JSON or a read-only
AWS control-plane response into a trusted host shutdown attestation.

| Gate | Code delivery | Live proof required / current disposition |
| --- | --- | --- |
| Destructive Terraform-plan protection | Offline `terraform_plan_guard.py` rejects deletes/replacements, sensitive managed updates, unknown resource actions/drift | Independently review the exact account/state, encrypted plan and apply identity. Existing RDS has `skip_final_snapshot=true`, so retiring it would require explicit snapshot and recovery safeguards. **NO-GO** |
| Existing billable Dev baseline | Operator-reported live inventory on 30 Nov 2026: four ECS services 1/1, encrypted 20 GiB RDS, one-node Redis, ALB/CloudFront active. Repository tooling also has fake-AWS tests | Inventory **OPERATOR-REPORTED PASS**; independently verify evidence before apply. Existing Dev billing attribution **BLOCKED** because ECS tasks untagged, `propagateTags=NONE`; October $130.22 and November MTD $158.91 are **account-wide**, not HMS-only. Savings unverified |
| Foundation EC2/EBS/SSM/CloudFront-only SG | Terraform prepared, separate state, default `RuntimeState=unconfigured`. 30 Nov operator reported on-demand EC2 **NOT PROVISIONED** | Live VPC and two subnet candidates identified, no subnet or AMI approved. AWS-published CloudFront prefix-list **weight 55** plus reported 60-rule quota supports the single-ingress-rule design (5 spare), but live per-SG quota/role/plan not attested. Scoped plan role, private reviewed tfvars, state locking and exact plan **BLOCKED**. **NO-GO** until reviewed |
| Exclusive lifecycle operations | Disabled-by-default encrypted DynamoDB mutex; conditional acquire/release | Enable only with reviewed Terraform plan, scoped controller IAM, lock recovery SOP. **NO-GO** |
| Host identity and SSM status | `host_reconciliation.py` verifies expected tags, EBS encryption, status checks, SSM heartbeat and lock ownership | Real account evidence needed; online SSM != host process attestation. **NO-GO** |
| API admission barrier | Opt-in fail-closed HTTP write fence + atomic root-owned marker | Inspect ALL ingress paths, GET side effects, authenticated callbacks, local producers and actual in-flight API requests. **NO-GO** |
| API active requests | Process-local loopback counters and two-sample observer | Independently verify single worker process and no new request sources after barrier. **NO-GO** |
| Background work | HMS durable outbox + Celery/Redis inspection probe | Real worker/beat/DB job drain, broker counts, migrations, notification retries under full write fence; no unobserved producer. **NO-GO** |
| Isolated Fargate signer | Optional private Render activity RPC; read-only exact service/task inventory | Existing Fargate RPC is OFF; verify one task and no concurrent new signing calls, SG/TLS policies and producer fencing. **NO-GO** |
| PostgreSQL off-host backup | Operator-only custom-format `pg_dump`, versioned encrypted S3 upload and exact-version GET/checksum | Take final backup **after write/drain barrier**, check true object owner, retention, restore safety and production data exclusion. **NO-GO** |
| Restore drill | Isolated PostgreSQL 16 smoke utility plus optional exact table-name and row-count matching against a private source manifest | Independently prove global write fence, match real synthetic domain data and business invariants, authenticate manifest and restoration evidence. **NO-GO** |
| Combined independent read-only review | `pre_stop_review.py` verifies AWS host/lock, signer ECS task, exact S3 object checksum | Actual AWS credentials/targets and running host required; **ALWAYS** returns `stop_authorized=false`. **NO-GO** |
| Stop-only controller | Not implemented; no StopInstances grant or schedule | Protected trusted SSM collector, provenance, distributed fencing on all writes, failure injection and stop completion. **NO-GO** |
| HTTPS and end-to-end behavior | Foundation and separate existing application CI | Real trusted origin TLS, CloudFront XFF/CSRF, MFA, inspector offline sync, inspection and certificate regressions. **NO-GO** |
| Reversible cutover and retirement | Runbook/rollback design only | Two real stop/start rehearsals, restore and rollback, cost evidence, independent **explicit retirement approval**. **NO-GO** |

## Trusted evidence rules

1. **Never** use an arbitrary passing `shutdown_admission.py` JSON report as
   authority to stop the host. The validator only checks input consistency.
2. A future controller must independently re-query the lock and AWS identity
   **immediately before each state-changing step** and prove that all ingress,
   queues and background producers are fenced throughout the operation.
3. Reject any unknown signer replica, missed Celery queue, pending migration,
   stale SSM ping, failed download checksum, expired restore drill or
   interrupted lock. Do not override by fabricating zero counts.
4. Do not enable timer-based stop, unattended idle expiry or automatic lock
   stealing before two end-to-end recovery rehearsals have passed.
5. The Fargate signing key must remain only with the dedicated signer. The
   EC2 host must never receive that key, and the instance IAM policy must not
   be widened to gain access to it.
6. The original ECS/RDS/ElastiCache/ALB services remain active and billable
   until a separately reviewed and authorized retirement. A green PR saves
   no AWS cost on its own.

## Operator handoff requirements

A trusted AWS operator must provide: the reviewed 12-digit account ID and
region, VPC/subnet and AMI, the separately approved encrypted Terraform plan,
credentials with read-only STS/EC2/SSM/ECS/S3 permissions, a protected
DynamoDB lifecycle role, reviewed private HTTPS origin/certificate design,
backup S3 bucket lifecycle and encryption policies, and a synthetic
Dev-only restore drill reference. Private credentials, signing keys and
database dumps must **not** be added to the repository or GitHub artifacts.

**Release state:** draft PR for further review only. No merge, Terraform
apply, migration, cutover, shutdown, or resource retirement is authorized.
