# HMS on-demand Dev: isolated infrastructure foundation

**State: DRAFT / NOT READY FOR APPLY.** This is the first independently
reviewable slice of the [on-demand Dev architecture](../../../../docs/aws/on-demand-dev-rollout.md).
It does not create a working HMS environment by itself.

## Deliberate boundaries

- Uses its own Terraform state key: `hms/dev-on-demand/terraform.tfstate`.
- Creates **only** an EC2 instance, encrypted root and persistent data EBS, a
  retained EIP, CloudFront:443-only security group, and an SSM/ECR-pull instance
  profile.
- Does not import or alter the current ECS/RDS/ElastiCache/ALB, CloudFront,
  S3 media/history, or signing-PKI resources.
- No host bootstrap, container runtime, signer secret access, public DNS,
  CloudFront cutover, new API delivery workflow or automation is present yet.
- No password, local seed, signer key or customer data is included.
- The host role explicitly **denies Secrets Manager secret values**. The
  existing PKI trust boundary must be reviewed separately, not quietly widened.

## Before even planning

1. Inventory the live AWS account and baseline Cost Explorer; confirm Dev
   contains **synthetic data only** and its state/backups are understood.
2. Verify the intended account ID, subnet/VPC, reviewed x86 AL2023 AMI, EBS
   lifecycle and CloudFront managed-prefix-list quota. Replace placeholder
   values in a protected, uncommitted tfvars file.
3. Prove the approved Terraform role is scoped to this new state/resources
   before attempting the plan. Verify expected new costs including idle EBS/EIP.
4. Configure a separate **encrypted plan → structural review → exact-plan apply**
   workflow. Do not run `terraform apply` directly or use the old stack's
   apply workflow on this directory.
5. Approve the signer isolation strategy and HTTPS origin DNS/certificate
   before any runtime or traffic cutover.

Suggested validation **without AWS mutations**:

```sh
terraform fmt -check -recursive infra/terraform/envs/dev-on-demand
cd infra/terraform/envs/dev-on-demand
terraform init -backend=false -input=false
terraform validate
```

`terraform init -backend=false` still downloads providers; review the
provider lock and checksums in CI before treating validation as a release gate.
The existing production/development deployment workflows must stay unchanged.

## Recovery

Do not destroy this state to roll back an application. At this phase the safest
rollback is to **leave the new foundation unused**, with existing AWS Dev
still authoritative. If the host was ever created, obtain a reviewed plan and
protect EBS snapshots first. `prevent_destroy` on instance/data volume is
intentional. CloudFront must never point here until signing, TLS, auth, backups,
offline behavior and lifecycle controls pass their acceptance tests.
