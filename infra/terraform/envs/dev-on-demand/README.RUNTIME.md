# On-demand Dev controller security gate (Phase D draft)

This adds **only** an opt-in role for starting a prepared synthetic Dev host.
It does not grant EC2 StopInstances, TerminateInstances, IAM updates, SSM
RunCommand or secret-value access. It is not a deploy/safe-shutdown workflow.

- Terraform flag `enable_runtime_start_role` defaults to **false**.
- The Terraform instance is deliberately tagged `RuntimeState=unconfigured`.
  The workflow requires `ready`, which this PR cannot set. Another approved
  Terraform change will be necessary only after host/bootstrap, security,
  backups, PKI connectivity, TLS and inspection/certificate tests pass.
- The OIDC trust accepts only
  `repo:janisyed18/hms-2.0:environment:aws-dev-on-demand`. The workflow
  additionally checks `refs/heads/main`. GitHub must configure the
  `aws-dev-on-demand` Environment to allow protected main only, prevent
  admin bypass and require independent reviewer approval where supported.
- The runtime workflow has two manual boolean confirmations and no timer.
  Starting EC2 **does not** mean the application is ready for use.
- The IAM role permits StartInstances only on the exact Terraform-owned
  EC2 instance with a reviewed RuntimeState=ready tag. It has Describe
  permissions, and no broad EC2 modifications.
- Before testing use Terraform's encrypted plan -> review -> exact-plan apply
  process for this new state. The old Dev apply workflow must not be reused.
- After the reviewed apply, set the GitHub Environment variables
  `AWS_DEV_ON_DEMAND_ACCOUNT_ID`, `AWS_DEV_ON_DEMAND_INSTANCE_ID`,
  `AWS_DEV_ON_DEMAND_RUNTIME_ROLE_ARN` from reviewed Terraform outputs.
  None are to be populated from guesses or copied from a different account.

**Still prohibited:** AWS apply, running host, traffic cutover, signer secrets on
EC2, unattended stop, schema migration, data-copy or resource retirement.
