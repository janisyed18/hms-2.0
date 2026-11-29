# HMS AWS on-demand Dev container runtime (Phase B)

**Validation-only, not ready for AWS deployment or cutover.** This deployment
definition is separate from the repository-root local `docker-compose.yml`.
It does NOT provision or run the signing private key on EC2.

## Architecture

- PostgreSQL 16 and Redis 7 run on a **separately encrypted/mounted data EBS**.
  No published DB/Redis ports. Redis must require authentication.
- API, worker and beat use the **same immutable ECR backend digest**.
  The worker and beat are opt-in with `--profile background`, NOT started by
  default. Zero instances of either means no background notification delivery.
- Database migrations use the separate `release` profile and are **not**
  started on ordinary `docker compose up`. A controlled release workflow
  must verify an encrypted backup before explicitly invoking the one-shot
  `alembic upgrade head` container. No automatic schema downgrades.
- The signing engine remains the **existing isolated ECS/Fargate gRPC service**
  using its independently restricted signing role. Before any cutover, enable
  verified EC2-to-engine VPC networking and validate its certificate PKI.
- Nginx runs unprivileged and terminates TLS at 8443, published on host 443.
  Only CloudFront's origin-facing managed prefix list may reach the host.
  Never allow direct public access to 8000, 50051, 5432 or 6379.

## Required host-only files (never commit or put in CI artifacts)

Under root-owned `/etc/hms-on-demand`:
- `images.env`: immutable ECR/OCI image references for PostgreSQL, Redis,
  backend and nginx-unprivileged, plus HMS_CONFIG_DIR and HMS_DATA_ROOT
- `app.env`: deployed, **non-default** browser auth, DB/Redis credentials,
  origin secret, S3 media/history config, exact HTTPS staff + inspector origins,
  and external `CERTIFICATE_SERVICE_ADDRESS`
- `postgres_password`: random PostgreSQL password (never a default)
- `redis.conf`: Redis requirepass + persistence, with a random password
- `root-ca.cert.pem`: public trust anchor of the EXISTING certificate chain
- `tls/fullchain.pem`, `tls/privkey.pem`: verified origin certificate/key,
  with an automated renewal strategy and nginx-readable restricted permissions

A complete account-specific provisioning mechanism, including a safe secret
delivery process, is NOT implemented in this PR. The foundation instance role
has an explicit denial on all Secrets Manager secret values. Do not broaden
its signing-key permissions to make this runtime appear ready.

Mount an encrypted EBS volume at `/srv/hms-data` **by stable filesystem UUID**.
Do not format an existing volume. Precreate `postgres` and `redis` dirs with
correct container UID ownership. Use SELinux/AppArmor where supported, avoid
Docker socket mounting, use IMDSv2 and SSM rather than SSH.

`images.env` example placeholders (never use literal placeholders):
```dotenv
HMS_CONFIG_DIR=/etc/hms-on-demand
HMS_DATA_ROOT=/srv/hms-data
HMS_BACKEND_IMAGE=000000000000.dkr.ecr.ap-southeast-2.amazonaws.com/hms-dev-api@sha256:<64-hex>
HMS_POSTGRES_IMAGE=postgres@sha256:<64-hex>
HMS_REDIS_IMAGE=redis@sha256:<64-hex>
HMS_PROXY_IMAGE=nginxinc/nginx-unprivileged@sha256:<64-hex>
```

The app env file must at least contain the fields checked in
`scripts/preflight.py`, including:
`ENVIRONMENT=dev`, `AUTH_MODE=bearer`,
`AUTH_DEV_HEADERS_ENABLED=false`,
`AUTH_DEV_ALLOW_ROLE_FALLBACK=false`,
`AUTH_BROWSER_COOKIE_SECURE=true`, `OBJECT_STORAGE_BACKEND=s3`,
`DATABASE_URL`, `REDIS_URL`, `CERTIFICATE_SERVICE_ADDRESS`,
`SECURITY_EDGE_SHARED_SECRET`, `CERTIFICATE_TRUST_ANCHOR_PATH`,
`AUTH_BROWSER_ALLOWED_ORIGINS`, `PUBLIC_BASE_URL`,
`AUTH_BEARER_HMAC_SECRET`, `AUTH_MFA_ENCRYPTION_KEY`,
`AUTH_RECOVERY_CODE_PEPPER`, `AUTH_PASSWORD_RESET_ENCRYPTION_KEY`,
`OBJECT_STORAGE_S3_BUCKET` and `HISTORY_OBJECT_STORAGE_S3_BUCKET`.

**Do not** run `docker compose up` before an approved source-of-secrets,
certificate chain, VPC signer connection and encrypted data mount are verified.

## Read-only validation on an approved host

```bash
python3 deploy/aws/dev-on-demand/scripts/preflight.py \
  --images /etc/hms-on-demand/images.env \
  --app /etc/hms-on-demand/app.env \
  --config-dir /etc/hms-on-demand \
  --data-dir /srv/hms-data
```

The preflight prints only generic pass/fail and never prints secret contents.
It checks configuration structure and filesystem safety, but does not replace
TLS-chain verification, database restore tests or end-to-end testing.

## Backup verification and shutdown evidence (review-only)

The new safety gate validates an evidence contract but does not grant permission
to stop EC2. To exercise it against candidate synthetic evidence:

```bash
python3 deploy/aws/dev-on-demand/scripts/shutdown_admission.py \
  --evidence /secure/path/candidate-evidence.json \
  --instance-id i-REVIEWED-ID \
  --expected-account REVIEWED-12-DIGIT-ACCOUNT
```

**A passing JSON report does not authorize shutdown.** A trusted AWS/SSM
collector must independently prove quiescence and prevent races with migrations,
signing, notification relays and newly arriving API requests.

A separate AWS read-only tool verifies an actual S3 object version by querying
bucket ownership/location/versioning, HEAD metadata, encryption and fetching
the exact version to re-hash its contents:

```bash
python3 deploy/aws/dev-on-demand/scripts/verify_s3_backup.py \
  --profile hf-dev --expected-account REVIEWED-12-DIGIT-ACCOUNT \
  --bucket APPROVED-PRIVATE-BACKUP-BUCKET \
  --key hms/dev-on-demand/backups/REVIEWED-OBJECT \
  --version-id REVIEWED-VERSION \
  --sha256 REVIEWED-64-CHAR-HEX-DIGEST
```

This requires separately approved read-only S3 permissions and an **existing**
backup object. Neither script creates backups, writes S3 objects, runs a
PostgreSQL restore, drains Celery, or stops/starts AWS resources. A genuine,
independently verified recovery drill, backup writer and trusted controller
remain blocking tasks. See SHUTDOWN-ADMISSION.md.

## Manual PostgreSQL backup producer (NOT a shutdown controller)

The explicitly gated backup producer is available at
scripts/backup_writer.py. It uses the *running* local PostgreSQL container and
an approved read/write AWS CLI profile. It never stops services, executes AWS
EC2 APIs, restores a database or modifies the existing ECS/RDS environment.

Example, **only on a separately reviewed synthetic-only Dev host** with an
already installed, validated Docker Compose runtime and an approved S3 bucket:

```bash
python3 deploy/aws/dev-on-demand/scripts/backup_writer.py \
  --execute --confirm-synthetic-only \
  --profile hf-dev --expected-account REVIEWED-12-DIGIT-ID \
  --bucket REVIEWED-PRIVATE-VERSIONED-DEV-BACKUP-BUCKET
```

The host-side preflight must pass and /srv/hms-data must be an encrypted EBS
mount. The script checks destination account, region, versioning and all S3
public-access-block settings **before upload**, produces a custom pg_dump,
checks it with pg_restore --list, uploads with SSE-S3 and a unique key,
requires a returned version ID, then fetches that exact object version and
verifies SHA-256. Temporary local archive bytes are removed on success/failure.
Never send backup output or secrets to public CI logs/artifacts.

**Restore is still unproven.** pg_restore --list is only structural checking;
before any shutdown control is activated, independently restore a real backup
into a disposable PostgreSQL installation of the correct engine version,
query schema/business data, and store a protected restore-drill attestation.
An S3 upload + GET is not proof that a backup will restore successfully.

A standalone successful dump can be taken without stopping writes because
pg_dump uses a consistent snapshot. It **cannot** serve as a shutdown backup
unless the separately trusted controller has already blocked incoming writes,
drained all queues/jobs and maintained an exclusive lock through the full
operation. The new script never fabricates that evidence.


## Isolated local restore drill (not a stop authorization)

A separate, explicit restoration smoke test is provided at
scripts/restore_drill.py. Stage a verified **synthetic-only** custom-format
backup on encrypted EBS with owner-only file permissions. On a reviewed
machine with Docker and a pinned official PostgreSQL 16 image digest:

```bash
python3 deploy/aws/dev-on-demand/scripts/restore_drill.py \
  --execute --confirm-synthetic-only \
  --image 'REVIEWED-POSTGRES16-IMAGE@sha256:REVIEWED-DIGEST' \
  --archive /srv/hms-data/staging/verified-postgres.dump \
  --data-dir /srv/hms-data
```

It launches an isolated PostgreSQL 16 container with no network, no published
ports, no existing HMS database volumes, a read-only container root, and
temporary in-memory PG storage. It restores the archive with pg_restore
--exit-on-error, queries the count of public tables, and removes the disposable
container on success or failure. No live HMS database is modified and no AWS
API is called. On failure to clean up the test container, the command fails.

This is a **local restore smoke test**, not a cryptographically authenticated
restore attestation or full data-integrity proof. Before any stop controller is
authorized, compare expected domain-table row counts/checksums against the
original database, audit the restore context, authenticate the evidence through
a trusted controller, verify available storage for the restore, and test
failure-recovery procedures. The disposable Docker test has not been exercised
on the real AWS runtime by CI; current tests use fake Docker commands.


## Exclusive lifecycle lock and local Docker probe (review-only)

The DynamoDB table in `infra/terraform/envs/dev-on-demand/lifecycle-lock.tf`
uses pay-per-request billing, SSE and deletion protection, but the Terraform
flag `enable_lifecycle_lock = false` leaves it unprovisioned by default.
**No IAM role can modify it** in this PR. The CLI below is a design interface;
it requires independent approval and a narrowly scoped AWS identity before use.

```bash
python3 deploy/aws/dev-on-demand/scripts/lifecycle_lock.py \
  --acquire --execute --confirm-protected-environment \
  --profile hf-dev --expected-account REVIEWED-12-DIGIT-ID
# Record the unique owner token securely; do not put it in public CI logs.
python3 deploy/aws/dev-on-demand/scripts/lifecycle_lock.py \
  --check --owner REVIEWED-32-HEX-OWNER \
  --profile hf-dev --expected-account REVIEWED-12-DIGIT-ID
python3 deploy/aws/dev-on-demand/scripts/lifecycle_lock.py \
  --release --execute --confirm-protected-environment \
  --owner REVIEWED-32-HEX-OWNER \
  --profile hf-dev --expected-account REVIEWED-12-DIGIT-ID
```

The mutex refuses overlapping writers with atomic conditional writes; release
requires the original owner. It has **no automatic TTL**: a stranded lock
requires independent review before manual recovery. This prevents an elapsed
lease from allowing a second operator to overlap a still-running backup.

The separate read-only probe checks Compose service health and confirms that
API/proxy/worker/Beat/migrate are not running, while PostgreSQL and Redis are
healthy. It does not touch containers:

```bash
python3 deploy/aws/dev-on-demand/scripts/docker_shutdown_probe.py \
  --images-file /etc/hms-on-demand/images.env
```

**Neither a held lock nor a passing Docker probe authorizes stopping EC2.**
Remaining mandatory data sources include external write fencing, Celery broker
queues, signer quiescence, notification outbox, SSM-proven host identity, off-host
backup and independently verified restoration. The existing
`shutdown_admission.py` cannot authenticate supplied JSON.
See `LIFECYCLE-CONTROLLER.md` for the next implementation boundary.

## Pre-drain HMS workload probe (observational, not stop authorization)

The backend image now includes
`hms_backend.app.tooling.on_demand_workload_probe`.
Execute it in a disposable API-image container **while the normal Celery
worker is running**, after host preflight and with the synthetic Dev database
and Redis available. Do not run against the existing ECS/RDS system.

```sh
docker compose --env-file /etc/hms-on-demand/images.env \
  -f deploy/aws/dev-on-demand/compose.yml \
  --profile background run --rm --no-deps -T \
  --entrypoint python api \
  -m hms_backend.app.tooling.on_demand_workload_probe
```

It checks four actual HMS persisted sources: unprocessed
`notification_outbox` events, notifications in PENDING/SENDING,
password-reset deliveries in PENDING/SENDING, and certificate batch jobs in
PENDING/RUNNING. It also observes the local Redis transport's default Celery
queue/priority lists and unacked hash/index, and asks exactly one responsive
Celery worker for its active, reserved, scheduled and consumed queues.

Exit 0 means these **known** sources returned zero; exit 2 means they
reported pending work; exit 1 means the observation is incomplete/unknown.
Output reports only aggregate counts, not customer data or credentials.
Celery inspection uses transient broker control broadcasts, so this probe
is observational rather than entirely network-read-only.

**Not proved:** global write fencing, incoming API requests, other producers,
future scheduled work, out-of-band queues, DB migrations, separate Fargate
signer RPC activity, independently authenticated host status, final backup
or restore. The output always says `sufficient_to_stop_ec2=false`.
Run a separate post-drain measurement and verify every independent source
before considering any future stop role. This command is currently
unexercised against live AWS; tests use SQLite and fake Redis/Celery.

## HTTP write fencing — manually controlled, Dev-only

The new AWS Compose configuration mounts the host-owned
`/etc/hms-on-demand/maintenance` directory **read-only** into the
API at `/run/hms-maintenance`, sets
`ON_DEMAND_WRITE_FENCE_PATH=/run/hms-maintenance/state`, and
the backend refuses all POST/PUT/PATCH/DELETE HTTP methods unless that file
contains exactly `open\n`. Invalid, symlinked, missing, unreadable
or group/world-writable state fails closed to HTTP 503 (no-store).

Root-owned configuration must contain
`/etc/hms-on-demand/maintenance/state`, initially `blocked`
with a trailing newline. Add the above setting to the private
`/etc/hms-on-demand/app.env` too: the preflight checks for the
exact expected path and validates the host marker before any deployment.

On an **approved synthetic-only** new Dev host, after independent review:
```sh
sudo python3 deploy/aws/dev-on-demand/scripts/set_write_fence.py \
  --block --execute --confirm-synthetic-dev
# Review upstream routing, worker state and recovery before reopening:
sudo python3 deploy/aws/dev-on-demand/scripts/set_write_fence.py \
  --open --execute --confirm-synthetic-dev --confirm-reviewed-resume
```

This tool atomically replaces the state file and syncs the parent directory.
It has no Docker/AWS/database side effects. An existing ECS deployment with the
setting absent retains previous behavior. **This blocks only newly admitted
HTTP writes**; it is NOT a global write fence across queued jobs, GET endpoints
with side effects, direct DB/Redis access or already-running requests. Request
draining, complete API route audit, and a trusted external ingress barrier
remain required before shutdown.

## Isolated Fargate signer activity observations (disabled by default)

The dedicated certificate service now supports a private, read-only gRPC
activity RPC **only when** `HMS_CERT_ACTIVITY_PROBE_ENABLED=true` is
provided in a separately reviewed signer deployment. The default is false,
so the existing ECS task exposes no new RPC and signing-key permissions remain
unchanged. This change does NOT deploy or restart the signer.

Once that opt-in is separately reviewed and a single signer target is known,
a short-lived API-image container can query two activity snapshots:
```sh
docker compose --env-file /etc/hms-on-demand/images.env \
  -f deploy/aws/dev-on-demand/compose.yml \
  run --rm --no-deps -T --entrypoint python api \
  -m hms_backend.app.tooling.on_demand_signer_probe
```

The sampler checks a stable process generation, consistent started/completed
counters and no new render across observations. Exit 0 means the **sampled**
signer was idle, 2 means it was active, and 1 means inaccessible/unknown.
It never attests to other ECS replicas, future renders or an external
write barrier and always reports `sufficient_to_stop_ec2=false`.
An authenticated ECS desired/running count of exactly one and verified
write admission barrier remain independent mandatory checks.

## API in-flight activity observations (not an authorization)

The backend now has a loopback-only internal activity endpoint at
/_internal/on-demand/http-activity, available only inside the synthetic Dev
API container with the on-demand write fence enabled. Existing ECS API
deployments leave it disabled, and Nginx does not proxy this path.

The endpoint exposes process generation, started/completed API requests,
active API requests and active writes; it never includes request URLs, header
values, tokens or customer data. Execute the two-sample observer inside a
running on-demand API container:

    docker compose --env-file /etc/hms-on-demand/images.env \
      -f deploy/aws/dev-on-demand/compose.yml \
      exec -T api python -m hms_backend.app.tooling.on_demand_http_activity_probe

Exit 0 means one sampled process had zero active /api/ requests and no new
requests between samples; exit 2 means work was seen, and exit 1 means the
observation is unavailable or inconsistent. The output always explicitly
denies stop authorization. Health endpoints are excluded to avoid treating
readiness checks as application work; multiple server processes require
separate verification.

## Read-only exact ECS signer task inventory

From an approved workstation with read-only AWS credentials:

    python3 deploy/aws/dev-on-demand/scripts/signer_ecs_inventory.py \
      --profile hf-dev --expected-account REVIEWED-12-DIGIT-ACCOUNT

This verifies exact AWS account, ECS service/deployment stability, one
running signer Fargate task in the service and task family, no pending tasks
or unaccounted-for standalone tasks, and matching task ARN/definition.
Only STS identity and ECS list/describe calls are made. No signing secrets
are read, and this does not prove current or future Render RPC inactivity.

For future safe shutdown: enforce external ingress and write fences first,
verify durable HMS/Celery work, sample API and Fargate signer activity while
both are running, stop application containers after proper draining,
recheck Docker and backup/recovery evidence, and require independently
authenticated AWS/SSM observations and a held distributed lifecycle lock.
No part of this PR permits StopInstances.

## Read-only AWS pre-stop reconciliation (no stop authority)

The following utilities now cover the AWS control-plane evidence *only*:
`scripts/host_reconciliation.py` checks reviewed EC2 identity, healthy
instance/system status, encrypted synthetic-only EBS data volume, a recent
online SSM agent and strongly consistent DynamoDB lock ownership.
`scripts/pre_stop_review.py` combines this with exact Fargate signer task
inventory and independent S3 backup version readback, then **rechecks lock
ownership**. These tools do not send SSM commands or change EC2 state.

Example, only after the dedicated lock has been provisioned through a
reviewed Terraform apply, the running host is manually tagged ready after
bootstrap, and a versioned off-host synthetic-data backup exists:

```sh
python3 deploy/aws/dev-on-demand/scripts/pre_stop_review.py \
  --profile hf-dev --expected-account REVIEWED-12-DIGIT-ID \
  --instance-id i-REVIEWED-ID --lock-owner PRIVATE-32-HEX-OWNER \
  --bucket APPROVED-PRIVATE-VERSIONED-BUCKET \
  --key hms/dev-on-demand/backups/REVIEWED-OBJECT \
  --version-id REVIEWED-OBJECT-VERSION \
  --sha256 REVIEWED-64-HEX-DIGEST
```

**All positive observations still return
`stop_authorized=false` and `sufficient_to_stop_ec2=false`, and the CLI
exits status 3 (explicit NO-GO) rather than success.**
An online SSM Agent does not prove that the mount is formatted, application
processes have drained, or the actual host has been attested. The task
inventory does not block new certificate renders. The S3 object checksum does
not establish transaction ordering, a fresh post-fence backup, or successful
business-data restoration. The dedicated lifecycle lock is disabled by
default; these commands cannot pass until its infrastructure and operator
access have been approved.

Do not copy positive results into a fabricated
`shutdown_admission.py` JSON report. A future protected controller must
collect SSM host evidence itself, fence all writers, correlate each source
under the same lock, verify a real isolated recovery drill and protect the
stop-only identity from bypass or races.

## Source-to-restore table-count verification (manual, synthetic-only)

The earlier isolated `restore_drill.py` only proved that PostgreSQL could
restore an archive and that public tables existed. It now optionally compares
**every public base table name and exact row count** against a separate private
source manifest. A missing manifest leaves
`source_manifest_row_counts_match=false` rather than claiming data integrity.

Capture the manifest **only after independent external write exclusion and
queue drain** are already proven on a reviewed synthetic-only EC2 host:

```sh
python3 deploy/aws/dev-on-demand/scripts/source_row_counts.py \
  --confirm-synthetic-only --confirm-external-writes-fenced \
  --output /srv/hms-data/staging/source-row-counts.json
```

The script requires the host marker to contain `blocked`, validates EBS and
configuration, and reads real per-table counts through the local PostgreSQL
container. It writes the manifest as a new owner-only file (0600) on the
encrypted data volume; an existing file is not overwritten.

Rehearse restoration of an independently verified custom-format S3 archive
staged on the same encrypted data volume with permissions 0600:

```sh
python3 deploy/aws/dev-on-demand/scripts/restore_drill.py \
  --execute --confirm-synthetic-only \
  --image 'REVIEWED-POSTGRES16-IMAGE@sha256:REVIEWED-DIGEST' \
  --archive /srv/hms-data/staging/verified-postgres.dump \
  --expected-counts-manifest /srv/hms-data/staging/source-row-counts.json
```

The rehearsal uses a temporary network-isolated PostgreSQL 16 instance,
refuses unexpected table names, missing/extra tables or mismatched counts,
and removes the test database even after a failed comparison. No row
contents are printed, and the receipt contains only a canonical SHA-256
fingerprint of the counts. A **matching manifest is not an authenticated
restoration attestation**: the source may not have been fully fenced, a
malicious source manifest can be fabricated, and matching row counts cannot
prove each row's contents or downstream certificate correctness.

Keep `authenticated_shutdown_evidence=false` and
`sufficient_to_stop_ec2=false` until the independent live control plane
attests source/fence integrity, verifies domain invariants, and certifies a
separate recovery test.

## Source row-count snapshot consistency

The source counts are collected through **one PostgreSQL
read-only, repeatable-read transaction**, not independent per-table sessions.
This ensures every reported table count uses one MVCC database snapshot;
it does **not** prove that external writers were fenced, that dump and
manifest were captured at the same snapshot, or that all row contents match.

## D6: snapshot the currently billable Dev service capacity (read-only)

Before evaluating any cost reduction, a trusted operator with **read-only**
AWS access can inventory the current pre-cutover service capacity:

```sh
python3 deploy/aws/dev-on-demand/scripts/current_dev_baseline.py \
  --profile hf-dev --expected-account REVIEWED-12-DIGIT-ACCOUNT
```

The command checks account identity first and then the exact HMS Dev
ECS cluster/services (API, worker, Beat, signer), encrypted RDS PostgreSQL,
Redis ElastiCache cluster and application ALB. It returns sanitized
resource types, sizes, ECS task counts and statuses only. It does NOT
collect RDS endpoints, credentials, signing keys or customer data and
uses no AWS write APIs. An absent, duplicated or mismatched resource
fails closed. It is suitable for operator review, not cost accounting.

**Important:** The result does not include NAT/network transfer charges,
EBS, S3, CloudFront, AWS WAF, request costs, or other services. Actual
charges must be corroborated by AWS Cost Explorer/billing data from the
correct account and allocation tags. A zero ECS desired count does not
mean zero AWS cost, and CI synthetic fixtures are not live inventory.
The command explicitly reports `costs_verified=false`,
`savings_realized=false`, `stop_authorized=false` and
`retirement_authorized=false`. Do not treat it as permission to
delete RDS, Redis, an ALB, an ECS service or protected history.

## Offline Terraform plan deletion/replacement guard

`scripts/terraform_plan_guard.py` inspects a local Terraform plan JSON file
without AWS credentials and **refuses ALL resource deletes, replacements,
state-forgets and updates to the existing HMS Dev RDS/Redis/Fargate,
signer PKI, S3 history and CloudFront identities**. It permits an
ordinary planned creation or read-only data lookup for review, but
**always exits status 3 (NO-GO)** even for a non-destructive candidate.
Unknown JSON format, drift, duplicate resources or unrecognized actions
fail closed (exit 1). No Terraform operation is executed by this script.

On a reviewed workstation, after independently generating an **unapplied**
binary plan, use a private directory and never upload the raw plan JSON
(which may contain secrets) to GitHub, CI artifacts or chat:

```sh
umask 077
terraform show -json /secure/path/reviewed-unapplied.tfplan \
  > /secure/path/reviewed-plan.json
python3 deploy/aws/dev-on-demand/scripts/terraform_plan_guard.py \
  --plan-json /secure/path/reviewed-plan.json
```

**Important existing Dev risk:** `infra/terraform/envs/dev/main.tf`
currently configures `aws_db_instance.postgres` with
`skip_final_snapshot = true`. A future retirement/destroy plan MUST
NOT proceed using that setting. Enable reviewed retention/snapshot
protection and verify independent encrypted restorable backups before
a separately authorized retirement plan. A successful static scan is
never evidence that Terraform state, AWS account, IAM and recovery
conditions are approved.

## Remaining mandatory phases

1. Approve operating model for the isolated on-demand Fargate signer.
   The existing Dev deploy preflight currently requires signer desiredCount >=1
   and is not compatible with indiscriminate zero-scaling.
2. Add scoped role and workload identities (S3 access, non-signing secrets,
   TLS cert lifecycle), and dedicated reviewed Terraform plan/review/apply.
3. Create a safe lifecycle controller: lock, lease/expiry, SSM verified boot,
   migrations, job draining, verified backups, post-stop checks.
4. Preview through real HTTPS origin, test XFF spoofing/cookies/MFA/certificates,
   retest scheduling and inspector offline sync; then review reversible cutover.
5. Retire old RDS/Redis/ALB/ECS **only by separately approved plan**, after
   restore rehearsal. Keep PKI secrets and Object Lock history.

Static validation: `python3 -m unittest discover -s deploy/aws/dev-on-demand/tests -v`.
