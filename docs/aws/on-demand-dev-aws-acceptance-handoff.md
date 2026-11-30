# HMS 2.0 — AWS Dev read-only acceptance handoff

**Workstream:** PR #143, synthetic-only on-demand Dev.  
**Release decision:** NO-GO for Terraform apply, EC2 stop, traffic cutover,
migrations and legacy resource retirement. **No deployment has occurred.**

## Evidence provenance

- The external operator/Codex audit reported AWS identity
  `558215002582`, `ap-southeast-2`, `hf-dev`, with existing
  `hms-dev` ECS (four Fargate services), PostgreSQL RDS, Redis and ALB
  running; on-demand EC2 and lifecycle table absent.
- GitHub repository CI tests validate code behavior, **not** production AWS
  state, real permissions, price allocation or actual recovery.
- This branch's added cost attribution and scenario tools have **not** been
  run with live AWS credentials here. Do not label their fake-AWS tests
  as live evidence.
- The **updated operator-supplied 30 Nov 2026 audit** reports approximately
  **USD 130.22 for the complete October 2026 month** and **USD 158.91 for
  November month-to-date**, account-wide. Neither is an HMS-only bill;
  October and incomplete November are not directly comparable.
- Live operator findings include `propagateTags=NONE`, managed tags disabled
  and no tags on running ECS tasks. The project tag subtotal cannot be treated
  as complete Fargate attribution. No manual RDS snapshots were found; this
  **does not prove that automated backups are absent**.
- The operator reports `AWSReservedSSO_AdministratorAccess` as the AWS audit
  identity. This is evidence of account access, **not** approval to use broad
  administrative permissions to generate/apply Terraform plans or deploy.
  An independently reviewed narrowly scoped plan identity remains required.
- Evidence is pasted operator output, not an independent AWS API response
  from this GitHub-only session. Preserve its original timestamps and
  independently review sensitive source evidence before acting.

## Status update: 30 November 2026 live AWS audit

Read the structured, provenance-qualified evidence in
[`on-demand-dev-live-audit-2026-11-30.md`](on-demand-dev-live-audit-2026-11-30.md).
The existing managed Dev services are reported healthy, with **no new on-demand
EC2 or lifecycle DynamoDB table provisioned**. Latest independently verified
GitHub CI at PR #143 head `7660311`: **7/7 jobs passed**, plus both static
AWS validation workflows. This is **not** a live Terraform plan or apply
authorization.

Immediate next milestone: review real AMI/VPC/subnet, trust boundaries,
CloudFront prefix-list SG quota, state lock/backend permissions and a
private, immutable **unapplied** Terraform plan. Do not change existing Dev
resource tag propagation, create snapshots, use IAM admin for apply, or run
remote Terraform initialization under an inspection-only mandate.

## 30 Nov plan-input evidence and quota review

See [`on-demand-dev-live-audit-2026-11-30.md`](on-demand-dev-live-audit-2026-11-30.md)
for the two operator-reported subnet IDs, three **unapproved** AMI
candidates, confirmed existing VPC and backend table, and the account
identity used in the investigation.

AWS documents the managed CloudFront origin-facing prefix list's
**security group rule weight as 55**, independent of its 52 observed entries.
The existing account was reported to allow 60 inbound rules per SG;
the proposed single HTTPS ingress rule consumes 55 of these quota units,
leaving 5. This eliminates the *documentation-level* uncertainty, but
a final per-SG quota/rule evaluation remains a live review gate, and
origin authentication is still necessary because other AWS CloudFront
distributions share those source ranges.

`versions.tf` now uses the same `Project = "BAT HMS 2.0"` default tag
as the existing Dev Terraform. That prevents the proposed foundation's
resources from being split into a different Project tag category.
It does **not** retroactively attribute existing untagged Fargate tasks.

No IAM plan role has been authorized; use a newly reviewed scoped role,
not `AWSReservedSSO_AdministratorAccess`, for any future state inspection,
locking or planning workflow. The exact plan must still be derived through
a controlled and separately approved state-access process.

## A. Existing Dev cost attribution: read-only operator commands

Before executing, use reviewed AWS SSO session and a role with
`sts:GetCallerIdentity`, `ce:GetTags`, `ce:GetCostAndUsage`.
Cost Explorer API queries may carry a small AWS fee. **Do not** use broad
AWS mutation permissions, change cost allocation tags or print secrets.

```sh
aws sso login --profile hf-dev
aws sts get-caller-identity --profile hf-dev --query Account --output text
# Must equal 558215002582; otherwise STOP.

python3 deploy/aws/dev-on-demand/scripts/current_dev_baseline.py \
  --profile hf-dev --expected-account 558215002582

python3 deploy/aws/dev-on-demand/scripts/cost_allocation_audit.py \
  --profile hf-dev --expected-account 558215002582 \
  --start 2026-11-01 --end 2026-11-30
```

The attribution script uses the existing Terraform
`Project = "BAT HMS 2.0"` tag and queries Cost Explorer by Project and AWS
service. It displays the *tagged observed* subtotal, untagged charges,
other-project charges and estimated-status; it **never** claims the tagged
subtotal equals the complete HMS bill. CloudFront/global charges and
shared VPC, NAT, S3, discounts, tax and untagged expenses require a
separate reconciliation. If Cost Explorer doesn't expose this tag for
the period, **BLOCK** rather than fabricate HMS-specific dollars.

AWS requires cost allocation tags to be activated in Billing before
reports can reliably use them. Activating tags is an **AWS mutation**
requiring a separate approval; old costs may remain unallocated.

### ECS Fargate allocation coverage check

The existing Dev Terraform `aws_ecs_service` blocks do not explicitly set
`propagate_tags`. AWS defaults ECS task tag propagation to NONE; merely
tagging the service via Terraform provider default tags does not guarantee
new or existing Fargate task costs appear under `Project` in Cost Explorer.
The updated `current_dev_baseline.py` records the *live service's*
`propagateTags` value as an observation, but never claims historical
task-level tag coverage was verified. If NONE or missing, reconcile task
usage through the Cost and Usage Report and independent resource evidence.
Changing task tag propagation is a **separate AWS service configuration
change** and must not happen during this read-only audit.

See AWS ECS tagging documentation:
https://docs.aws.amazon.com/AmazonECS/latest/developerguide/ecs-using-tags.html

## B. Four utilization scenarios, with no invented rates

Create a *private* local JSON file with current, independently reviewed
Sydney AWS Price List/Calculator or contract rates. Required exact fields:

```json
{
  "schema": 1,
  "region": "ap-southeast-2",
  "currency": "USD",
  "pricing_source": "https://aws.amazon.com/pricing/",
  "pricing_checked_at": "2026-11-29",
  "ec2_hourly_usd": "REPLACE_WITH_VERIFIED_USD_RATE",
  "runtime_variable_hourly_usd": "REPLACE_WITH_VERIFIED_USD_RATE",
  "persistent_ebs_monthly_usd": "REPLACE_WITH_VERIFIED_USD_AMOUNT",
  "public_ipv4_monthly_usd": "REPLACE_WITH_VERIFIED_USD_AMOUNT",
  "signer_fargate_monthly_usd": "REPLACE_WITH_VERIFIED_USD_AMOUNT",
  "other_retained_monthly_usd": "REPLACE_WITH_VERIFIED_USD_AMOUNT"
}
```

Use the reviewed file **only once rates are genuinely verified**:

```sh
python3 deploy/aws/dev-on-demand/scripts/cost_scenarios.py \
  --reviewed-prices /secure/path/hms-reviewed-aws-prices.json
```

The output compares 20, 80, 160 and 730 on-demand runtime hours per month.
It excludes existing RDS/Redis/ALB/ECS costs during parallel operation and
unmodeled services. **Do not present the forecasts as actual savings.**
Record each omitted category and baseline before discussing cutover economics.

## C. Exact on-demand Terraform plan review — no apply

Before producing a plan, separately review account identity, actual VPC,
subnet, AL2023 x86_64 AMI, CloudFront prefix list quota, current IAM roles,
GitHub OIDC trust, S3 backend state and DynamoDB lock access. Existing
on-demand example tfvars contain placeholders and MUST NOT be used.

`terraform init` and plan reading a remote backend require appropriate
AWS authorization and may create local files; get the operator's approved
read-only state-access method. If a plan is provided by a protected CI
workflow, verify its provenance/commit hash. Do not treat a shell-created
JSON file as an authenticated or apply-ready plan.

From an approved local working copy, after an explicitly scoped **read-only
plan** is generated, inspect it *locally*:

```sh
umask 077
terraform show -json /secure/path/reviewed.tfplan \
  > /secure/path/reviewed-plan.json
python3 deploy/aws/dev-on-demand/scripts/terraform_plan_guard.py \
  --plan-json /secure/path/reviewed-plan.json
```

`terraform show -json` can reveal sensitive values. Do not upload
the plan, JSON, provider state, or raw stdout to GitHub/ChatGPT.
The guard now accepts only the **exact isolated on-demand foundation
Terraform addresses** and read-only provider data sources. Any existing
resource updates, deletions, replacements, other AWS resources or drift
produce BLOCKED. A structurally benign plan still returns exit 3 (NO-GO).
Review and apply require an entirely separate approval process.

## D. Recovery and security acceptance evidence

The independent reviewer must collect and retain protected evidence for:

1. Approved account/subnet/AMI, CloudFront-origin security group and SSM
   healthy host, correct encrypted EBS mount and least-privilege IAM.
2. All client/API/webhook/GET-side-effect ingress and background producers
   fenced **continuously**, no direct origin bypass.
3. Consistent API HTTP in-flight=0; Celery active/reserved/scheduled=0;
   broker/unacked/outbox/migrations zero; no other tasks/hosts/replicas.
4. Exactly the reviewed signer ECS tasks with private authenticated gRPC
   activity, no ongoing Render calls and *new calls prevented*.
5. Exclusive DynamoDB lock held during all cross-service observations, with
   correct owner/fencing token and reliable failure recovery.
6. Final post-fence PostgreSQL dump, exact protected S3 version readback,
   SHA-256, encryption/versioning/retention and independent isolated restore.
7. Source-to-restore table counts **and business invariants/row-level data
   integrity**, not only `pg_restore --list` or fake fixture counts.
8. Real HTTPS/MFA/CSRF/offline inspector/certificate E2E checks, rollback
   proof and **two controlled stop/start recovery rehearsals**.

Existing `infra/terraform/envs/dev/main.tf` sets
`skip_final_snapshot = true` on RDS. This must be addressed as a dedicated
retirement blocker before any RDS destruction, not silently changed by the
new on-demand foundation. History retention policy and Object Lock also
require independent verification. No routine or script in this PR gives
StopInstances authority.

## E. Decision and approval separation

| Action | Decision | Required next evidence |
| --- | --- | --- |
| Finish CI and static review | Code-only | Exact-head CI and independent PR review |
| Read-only cost/inventory queries | Permitted with existing approved AWS read role | Approved account, tag coverage and detailed billing |
| Terraform plan review | Operator-only, read-only scoped access | Verified encrypted state and actual no-destroy plan |
| Terraform apply | **NO-GO** | Explicit apply approval of immutable plan, role, costs |
| Application deployment/migration | **NO-GO** | Synthetic-only host runtime and E2E evidence |
| EC2 shutdown or timer | **NO-GO** | Full authenticated global barrier and recovery tests |
| CloudFront cutover | **NO-GO** | Real HTTPS test and rollback signoff |
| Legacy resource retirement | **NO-GO** | Final RDS snapshots, restore, retained history, cost signoff |

All artifacts must stay with the approved account owner. Never place
signing keys, private credentials, dump data or plan JSON in CI logs or PR.
