# On-demand Dev shutdown evidence contract

Status: Validation-only. No new StopInstances IAM permission or shutdown
workflow is granted by this change.

## Required ordering

1. Trusted controller acquires an exclusive distributed lifecycle lock. GitHub
   concurrency alone is not a cross-actor lock.
2. Block incoming writes; stop Celery Beat; drain Celery active, reserved and
   scheduled jobs; check all Redis queues, notification outbox, migrations,
   certificate-signing requests and API in-flight requests.
3. Stop API and worker, then verify no new work appeared after the drain.
4. Flush Redis AOF, and take consistent PostgreSQL custom-format backup.
5. Validate archive with pg_restore list, upload under a reviewed S3 prefix
   to a versioned and encrypted bucket in the verified account, and read back
   the exact object version to verify its SHA256.
6. Independently restore a real PostgreSQL backup in a disposable environment.
   A successful pg_restore list is not a restoration test.
7. Immediately before any stop, use trustworthy AWS/SSM queries to authenticate
   current state, backup metadata, drained work and lock ownership.
8. Only then may a separately reviewed least-privilege IAM role stop the
   exact eligible Dev EC2 instance and verify EC2 state and preserved EBS.

## This PR

The Python evidence validator rejects stale/missing data, outstanding tasks,
unversioned or unverifiable backups, inconsistent checksums, and stale restore
drills. It is pure and read-only. An arbitrary JSON input can be fabricated,
so a positive result does not authorize stopping EC2. A trusted live collector,
off-host backup uploader, actual restore rehearsal, cross-actor lock and stop
role/workflow are still required and deliberately absent.

The existing signing engine continues running independently on Fargate and
requires a separate lifecycle review. The current Dev stack remains unchanged.

## Off-host S3 verifier

The verifier in scripts/verify_s3_backup.py is read-only. It requires the
approved account, exact object version, version-enabled bucket, AWS Sydney
location, server-side encryption, original SHA256 metadata, and a successful
full GET of that exact S3 object version with independently computed SHA256.

This is **not** a PostgreSQL restore test and cannot attest to job drain or
the authenticity of an arbitrary evidence.json. Even with a successful S3
verification, the StopInstances permission and workflow must remain absent
until the real trusted collector and recovery drill have been implemented.

## Manual backup producer (operator-only)

scripts/backup_writer.py is the first bounded step toward a real off-host
backup. It performs explicit opt-in PostgreSQL pg_dump, archive-list checking,
account-checked S3 upload, then exact-version S3 GET and SHA256 validation.
Its result includes restored_to_isolated_db=false and
sufficient_to_stop_ec2=false. The operation is **not** a drain controller and
does not submit StopInstances requests or attest to a restore.

A future shutdown workflow must separately authenticate the full quiescence
barrier and recent restore drill, cross-check the independently collected
AWS/SSM state, and hold a distributed lock until EC2 is confirmed stopped.

## Isolated restore smoke test

scripts/restore_drill.py is an explicitly gated Docker-only restoration test
using a temporary network-isolated PostgreSQL 16 container. It does not touch
live PostgreSQL volumes or call AWS; cleanup is mandatory. It proves that
pg_restore can restore the archive and that its public tables are queryable,
but it does not prove domain-level data correctness or establish independent
authenticated recovery evidence for StopInstances. Do not set the shutdown
evidence's restore_drill_passed flag from an untrusted local JSON receipt.


## HTTP fence and signer sampling limitations

The new maintenance marker closes **new API writes only**. The existing
write-fence middleware deliberately does not claim to drain in-flight HTTP
requests, disable Celery jobs, stop the signer or block other non-HTTP
database writers. The signer activity RPC is disabled in Fargate by default
and becomes available only after an explicit reviewed service deployment.
Two identical idle snapshots are not a distributed or future-work proof.

For shutdown, retain the independent complete task/HTTP drain, signed
service identity, protected backup and restore attestation requirements.
There is still no StopInstances role or automated power-off workflow.
