# Isolated state: NEVER share the existing hms/dev/terraform.tfstate key.
# Uses the existing protected Dev state bucket and locking table.
terraform {
  backend "s3" {
    bucket         = "hms-dev-terraform-state-558215002582-ap-southeast-2"
    key            = "hms/dev-on-demand/terraform.tfstate"
    region         = "ap-southeast-2"
    dynamodb_table = "hms-dev-terraform-locks"
    encrypt        = true
  }
}
