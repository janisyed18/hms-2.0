# HMS — on-demand AWS Dev rollout and rollback

**Status:** Phase A infrastructure + Phase B hardened runtime draft; **no AWS deployment authorization**.
**Account/region:** Operator-verified Dev account, Sydney (`ap-southeast-2`).
**Data:** Synthetic/test only. Never import production inspection/customer data.

## Proposed finish line

Run FastAPI, PostgreSQL 16, Redis 7, Celery worker/Beat and the dedicated
certificate engine on a normally-stopped x86 EC2 host with encrypted EBS. Retain
the existing S3/CloudFront static sites, ECR image registry, media/history S3,
GitHub OIDC, reviewed Terraform plan/apply workflow and certificate trust chain.

## Implementation PR sequence

| Stage | Changes | Fail-closed acceptance |
|---|---|---|
| A. Foundation (this PR) | Separate Terraform state; EC2/EBS/EIP; CloudFront-only 443 security group; SSM and image-pull IAM only; protective tests | `terraform fmt/validate`, CI workflow-scripts, exact infrastructure plan review |
| B. Hardened runtime (partially implemented) | Separate AWS Compose; immutable image references; private PostgreSQL/Redis; API/worker profile; unprivileged HTTPS proxy; read-only security preflight. AMI review, volume preparation and real end-to-end start/stop remain open | stop/start persistence; no plaintext/default secrets; PKI isolation design approved |
| C. Identity/TLS/PKI | Verified owned HTTPS origin DNS and certificate renewal; edge-secret injection; XFF tests for CloudFront → reverse proxy → API; explicit DEV signer boundary | TLS and spoofing tests, MFA/CSRF/cookies, certificate issuance/verification |
| D. Lifecycle + release (partial) | Gated manual start, disabled-by-default DynamoDB mutex, container-state probe, HMS database/Redis/Celery workload observer, versioned S3 backup readback, isolated PostgreSQL restore smoke test, and admission contract. Global write fence, Fargate signer activity, authenticated SSM evidence, stop, expiry and deployment remain outstanding | concurrency/idempotency tests, failure injection, backup restore rehearsal |
| E. Preview/cutover | Preview CloudFront origin, synthetic DB migration, full Playwright and inspector offline sync, reversible CloudFront origin toggle | explicit operator approval, two passing start/stop cycles, same-SHA CI |
| F. Retire managed stack | Separate reviewed destroy plan for unused ECS/RDS/ALB/Redis with all Object Lock history/PKI/S3 kept | last snapshot/restore evidence, no dual writes, recovery rehearsal, signed approval |

## Critical security constraints

1. The existing API trusts CloudFront→ALB→API and assumes **two forwarded
   proxy hops**. Switching to a reverse proxy is not a drop-in routing change.
   Validate actual header appending, strip attacker-supplied XFF and prove rate
   limiting cannot be bypassed. Do not change `SECURITY_TRUSTED_PROXY_HOPS`
   without tests.
2. The root CA **private key must never reach EC2**. The signer secret is
   currently readable only by the certificate-engine ECS execution role. The
   EC2 foundation explicitly cannot read any Secrets Manager values. Choose
   either separately isolated on-demand Fargate signing or a narrowly scoped
   synthetic-DEV signer delivery with a documented reduced isolation boundary.
3. Existing backend storage, history Object Lock, MFA keys and signing trust
   must never be replaced silently during Terraform ownership changes.
4. Never execute `docker-compose.yml` from the repository on a public host:
   it contains local/test auth defaults, host port mappings and local seed.
5. No routine CI job should wake AWS Dev. Only manually authorized, main-only
   GitHub Actions using OIDC may modify its runtime in future phases.
6. Never advertise Dev as healthy while stopped. Static sites may remain online
   but authenticated APIs must fail closed without caching private responses.
7. The existing Dev ECS signing-engine SG now supports an **optional**, disabled-by-default
   inbound gRPC/50051 rule from the reviewed on-demand EC2 security group.
   Leave `on_demand_origin_security_group_id = ""` until the replacement host
   is deployed in the correct VPC and the exact plan is reviewed. The signer
   remains in Fargate; **the EC2 role may not read signing secret values**.
8. EC2 application IAM and secret bootstrapping remain intentionally blocked:
   IMDSv2 hop limit 1 prevents Docker containers from borrowing EC2 credentials;
   never raise it or relax Secrets Manager denies as a shortcut. Approve a
   container-scoped AWS credential and non-signing-secret delivery design first.


## Runtime sequence required before cutover

**START:** acquire lease, validate account and instance, start EC2, check SSM,
data mount, TLS/cert, DB/Redis, signer, API and public API health, then record
expiry and optionally start workers.

**DEPLOY:** require green CI at an immutable SHA and matching ECR digests;
quiesce and back up DB; run Alembic exactly once; deploy by digest; verify
auth/roles, certificate chain, inspection lifecycle and queues. No automatic
schema downgrade on failure.

**STOP (NOT IMPLEMENTED):** acquire lock, reject if migration/signing/queue work is active; stop
Beat, drain workers, back up PostgreSQL and verify checksum, flush Redis AOF,
stop containers and database, sync EBS, stop EC2. Lease expiry must fail
closed or extend with alert rather than interrupt work.

## Recovery scenarios

- Bad container rollout with compatible schema: revert to the previously
  verified ECR digest and rerun smoke checks.
- Failed/incompatible migration: preserve backup; explicitly approve
  fix-forward or restore. Never automatically reverse Alembic blindly.
- Failed host/volume: attach retained encrypted data volume to reviewed
  replacement or restore encrypted EBS + logical PostgreSQL backups.
- During reversible cutover: change CloudFront origin back using a **reviewed
  Terraform plan**; prevent old/new DB simultaneous writes.
- After ECS/RDS retirement: recreate old stack from retained immutable plans
  and snapshots; recovery is slower and must be rehearsed.

## No-go gates

- [ ] Actual AWS cost and live inventory evidence reviewed
- [ ] Valid origin domain and trusted TLS configured; automatic renewal tested
- [ ] Explicit PKI trust-boundary decision approved
- [ ] Encrypted PostgreSQL backup restored in isolation
- [ ] Full CI, browser E2E, signed certificate and tamper audit tests pass
- [ ] Login, refresh cookie, origin/CSRF, client-IP and offline sync regressions pass
- [ ] Two stop/start cycles, concurrent deploy protection and failure injection pass
- [ ] CloudFront origin switch and ALB revert rehearsed
- [ ] Separate approval for retirement; protected history, secrets and snapshots intact

**No merge, apply, deploy, traffic switch, data migration or retirement
is authorized by this foundation PR.**
