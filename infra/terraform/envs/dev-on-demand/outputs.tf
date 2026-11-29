output "aws_account_id" {
  value       = data.aws_caller_identity.current.account_id
  description = "Verified AWS account."
}

output "instance_id" {
  value       = aws_instance.dev.id
  description = "On-demand Dev instance; leave stopped outside approved sessions."
}

output "elastic_ip" {
  value       = aws_eip.dev.public_ip
  description = "Stable HTTPS origin address; reserved IPs incur idle charges."
}

output "data_volume_id" {
  value       = aws_ebs_volume.data.id
  description = "Separate encrypted Dev data volume; NEVER automatically format."
}

output "origin_security_group_id" {
  value       = aws_security_group.origin.id
  description = "HTTPS ingress restricted to AWS CloudFront origin-facing prefix list."
}

output "instance_profile_name" {
  value       = aws_iam_instance_profile.instance.name
  description = "SSM + read-only approved ECR images; secret-value access denied."
}

output "runtime_start_role_arn" {
  description = "Manual OIDC role for powering on the prepared host; null unless explicitly enabled."
  value       = var.enable_runtime_start_role ? aws_iam_role.runtime_start[0].arn : null
}
