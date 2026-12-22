terraform {
  # >= 1.7: import blocks with for_each (used to adopt existing Access service
  # tokens instead of duplicating them).
  required_version = ">= 1.7"
  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 5.0"
    }
  }

  # Remote state is opt-in so local runs keep working with local state:
  #   cp backend.tf.example backend.tf
  #   terraform init -backend-config=backend.hcl -migrate-state
  # `backend.tf` / `backend.hcl` are git-ignored. See README.md §State.
}

provider "cloudflare" {
  # Pass via TF_VAR_cloudflare_api_token (never tfvars/committed files). The
  # variable is marked sensitive; use encrypted remote state (above) because
  # plan/state files can still contain sensitive-derived values.
  api_token = var.cloudflare_api_token
}
