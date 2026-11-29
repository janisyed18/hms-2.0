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
