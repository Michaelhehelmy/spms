terraform {
  required_version = ">= 1.5"
  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 5.0"
    }
  }

  # Remote-state scaffold (recommended). Local state is unencrypted on disk and
  # may contain values derived from variables. Uncomment, fill in, then run
  # `terraform init -migrate-state`:
  #
  # backend "s3" {
  #   bucket                      = "spms-terraform-state"
  #   key                         = "cloudflare/terraform.tfstate"
  #   region                      = "auto"
  #   endpoints                   = { s3 = "https://<account-id>.r2.cloudflarestorage.com" }
  #   skip_credentials_validation = true
  #   skip_region_validation      = true
  #   skip_requesting_account_id  = true
  #   encrypt                     = true
  # }
}

provider "cloudflare" {
  # Pass via TF_VAR_cloudflare_api_token (never tfvars/committed files). The
  # variable is marked sensitive; use encrypted remote state (above) because
  # plan/state files can still contain sensitive-derived values.
  api_token = var.cloudflare_api_token
}
