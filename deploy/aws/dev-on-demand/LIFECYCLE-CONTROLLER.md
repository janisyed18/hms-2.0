# HMS Dev on-demand lifecycle controller — guarded implementation boundary

**Status: DRY-RUN/READ-ONLY COMPONENTS ONLY. No live stop/start orchestration.**

## Already implemented on the draft branch

- Existing manual EC2 start workflow: main-only, protected GitHub environment,
  explicit approvals, approved account and `RuntimeState=ready`. It remains
  unable to start the `unconfigured` instance until separately approved.
- Separate DynamoDB lifecycle mutex: disabled-by-default table, on-demand billing,
  conditional `attribute_not_exists(LockName)` acquire, strongly consistent owner
  check, conditional owner-matched release. No TTL or automatic lock stealing.
- Docker Compose host probe: read-only `docker compose ps --all --format json`
  for all profiles, demands healthy Postgres/Redis and inactive API/proxy/Celery/
  migration containers. It **does not** prove job queue, data or signer drain.
- Earlier backup writer, independent S3 version readback, isolated PostgreSQL 16
  restore smoke, and shutdown evidence contract. None grants EC2 stop rights.

## Next implementation stage — MUST remain blocked until data sources exist

1. **Write fencing.** Close preview CloudFront ingress or enforce a server-side
   maintenance fence, reject new job scheduling, webhooks and authenticated writes.
   No direct public bypass. Confirm the fence across both app/web frontends.
2. **Trusted job drain.** Observe Celery active/reserved/scheduled tasks, Redis
   broker queues and notification outbox using live read-only service checks.
   Require zero or explicit, independently approved disposal of *synthetic*
   jobs. Include migrations, in-flight API requests and certificate engine gRPC
   work; unknown or unreachable sources = blocked.
3. **Authenticated evidence.** Controller must independently query AWS SSM with
   exact instance identity and collect an unforgeable signed/attested receipt
   for work status, under a scoped identity. JSON entered by operators or an
   ordinary EC2 user is **not** trusted shutdown evidence.
4. **Backups.** Maintain the exclusive lifecycle lock through a final
   post-fence pg_dump → encrypted, versioned, account-owned S3 upload → exact
   remote version GET/checksum. Persist a protected, audited receipt.
5. **Restore.** Verify restoration into a separate PostgreSQL instance with
   business-data integrity checks, not just public table counts. An independent
   trusted authority must certify the test and restore reference.
6. **Final admission.** Re-query all live sources and owner-matched distributed
   lock immediately before stop; ensure no operational actor can bypass locking.
   Only then add a **separate opt-in, exact-instance StopInstances role**,
   protected manual workflow, and completion checks. Add failure injection and
   two stop/start rehearsals.
7. **Timeouts.** Never automatically expire/steal an in-progress lock. A crashed
   controller must leave its resources blocked and require documented operator
   recovery. An eventual scheduled idle shutdown may be built only after the
   full stop/rollback acceptance suite.

## AWS impact of this PR

- `enable_lifecycle_lock` defaults false, so table cost remains zero until
  separately approved provisioning; when enabled, the pay-per-request table
  adds only usage-based charges.
- No new DynamoDB IAM writer role is created. Invoking the lock CLI requires
  independently approved, correct-account permissions.
- No EC2 StopInstances, DynamoDB lock recovery action, SSM remote command,
  CloudFront cutover, data migration or deployment is performed.
- Current managed ECS, RDS, ElastiCache and ALB remain authoritative and billable.


## HMS application-state pre-drain measurement

`backend/src/hms_backend/app/tooling/on_demand_workload_probe.py`
is the first observational adapter for actual HMS business state. The backend
image includes it, so an approved operator can run it in a temporary Compose
API container while the worker is alive. It reads transactional notification
and certificate-job counts from the DB, observes the dedicated Redis broker,
and broadcasts Celery inspection requests. All checks fail closed if one
worker or required table is unavailable, if queues differ from the expected
HMS default, or if work remains pending.

This is intentionally NOT a shutdown controller, and it does not emit a
trusted `shutdown_admission.py` report. In particular, it cannot
independently verify API inflight requests, VPC Fargate signer activity,
global write exclusion or the full worker universe. A passing observation
cannot populate those unverified fields or authorize EC2 StopInstances.


## New opt-in HTTP write fence

The API now has a host-controlled, fail-closed HTTP write fence configured
only in the isolated AWS Compose. It rejects POST/PUT/PATCH/DELETE unless
the mounted marker is explicitly `open` and readable. Existing
deployments with the setting omitted are unaffected. The host-only CLI can
atomically set `blocked` or reopen after separate confirmation.
Do not equate a successful fence operation with quiescence: preexisting requests,
background workers, GET handlers with side effects, external producers and
direct DB connections are unaffected. Independent upstream closure/in-flight
request counting and routing review must precede any backup/stop.

## Separate Fargate signer activity samples

The signer supports optional private gRPC counters and a generation token,
disabled unless a reviewed Fargate task sets
`HMS_CERT_ACTIVITY_PROBE_ENABLED=true`. The backend
`on_demand_signer_probe` samples one target twice, rejects
restart/other-replica races and incomplete data, and returns an
observational result. It is not a stop permission and cannot prove that
new RPCs are blocked after the sample. The controller still needs an
authenticated AWS ECS task-inventory check and a global admission barrier.

## API request and ECS signer inventory probes

The single-process API now tracks in-flight /api/ request lifetimes
and exposes only aggregate counters via a loopback-only internal endpoint
when the synthetic Dev write-fence setting is configured. The local
on_demand_http_activity_probe takes two snapshots, checks process generation,
counter consistency and stable zero activity. A passing result covers only
one process at that time, never all API instances or future arrivals.

The separate read-only signer_ecs_inventory.py checks approved AWS account,
exact hms-dev-certificate-engine service, rollout stability, and all tasks
belonging to its Fargate family. It prevents mistaking a sampled signer
process for the only task when another standalone task exists. Pair it with
the private gRPC activity sampler. The current deployments have not enabled
that gRPC RPC or been inventoried live with this script.

Remaining requirements: external write exclusion, authenticated host and
ECS evidence, real queue/migration drain, attested off-host backup and
business-data restoration, fenced locking and independent stop approval.

## Phase D4 — AWS identity and recovery-readiness review

The read-only `host_reconciliation.py` verifies an approved running
instance, IMDSv2 hop limit 1, encrypted synthetic EBS volume, EC2/system
status checks, a fresh SSM agent heartbeat and the operator's strongly
consistent DynamoDB lock ownership. It rechecks lock ownership at the
end of the sequence to detect simple cross-actor races.

The new `pre_stop_review.py` coordinates this evidence with the exact
ECS signer inventory and an exact-version encrypted S3 GET/re-hash. It
checks the lock again after the potentially long backup readback and
fails closed if any source cannot be trusted. It is **read-only AWS
inventory**, not a shutdown controller. Its status is always blocked
for EC2 stop because host process-level evidence and a global write
fence are not yet independently authenticated.

The missing trust boundary is material: a green test run, operator
JSON, or accessible SSM agent is not an independently authenticated
host workload attestation. Do not add an EC2 StopInstances IAM policy
or scheduled stop job before a separate SSM trust design and recovery
rehearsal are verified with real synthetic Dev infrastructure.

## D5: exact table counts during isolated recovery rehearsal

The observational `source_row_counts.py` captures a post-fence snapshot
of public table row counts from the running synthetic-only PostgreSQL
instance into a private EBS manifest. `restore_drill.py` now optionally
compares every table and row count against that manifest after restoring a
verified archive into a new isolated PostgreSQL 16 instance. Both tools
fail closed on malformed SQL identifiers or missing/extra/mismatching tables.

Source counts are now collected in a single read-only REPEATABLE READ
PostgreSQL transaction, and the private manifest is published atomically.
This still does not guarantee the **pg_dump and manifest share the same
snapshot**, prove that other writers were fenced, verify row-level hashes/
business invariants or authenticate the manifest producer. A trusted,
independently audited restore rehearsal with actual encrypted synthetic
data and verified service recovery remains an AWS acceptance gate.

## D6: read-only existing Dev cost-driver inventory

`current_dev_baseline.py` records sanitized capacity and status of the
exact existing hms-dev ECS services, PostgreSQL RDS, ElastiCache Redis and
API ALB, after AWS account identity verification. It neither provisions
the replacement EC2 host nor changes existing resources.

**Do not infer monthly USD costs or savings from inventory alone.**
Cost Explorer/billing reports, tag allocation and networking/S3/CloudFront
charges must be independently reviewed. The existing managed stack
continues to incur costs. No AWS account session was available here,
so unit tests use fake AWS responses and cannot certify real-world bills.

## D7: offline Terraform plan deletion protection

`terraform_plan_guard.py` rejects planned deletions, replacements and
changes to the existing sensitive Dev managed resources in a reviewed
local JSON plan. Read-only AWS data-source refreshes are permitted but do
not make a plan trusted. Even a benign plan returns exit 3, not exit 0,
because source authenticity, IAM, Terraform state lock and rollback
remain unverified.

**Do not destroy the old RDS** with its current
`skip_final_snapshot = true` configuration. The correct retirement
procedure must be separately proposed and prove an immutable final
snapshot, full logical restore, retention and rollback; this PR has
neither performed nor authorized those actions.
