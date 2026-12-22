terraform {
  required_version = ">= 1.10" # S3 native state locking (use_lockfile) needs 1.10+

  required_providers {
    # Needs a provider recent enough to support `invoked_via_function_url` on aws_lambda_permission.
    # I could not confirm the exact minimum version; if `terraform validate` rejects it, run
    # `terraform init -upgrade`, or use the CLI fallback in the README.
    aws     = { source = "hashicorp/aws", version = ">= 6.0" }
    archive = { source = "hashicorp/archive", version = "~> 2.4" }
  }

  # Remote state. Values come from backend.hcl (see backend.hcl.example and the README bootstrap step).
  backend "s3" {}
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { project = "fpl-ultimate", component = var.name, managed_by = "terraform" }
  }
}
