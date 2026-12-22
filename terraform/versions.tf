terraform {
  required_version = ">= 1.10" # S3 native state locking (use_lockfile) needs 1.10+

  required_providers {
    aws     = { source = "hashicorp/aws", version = ">= 5.0" }
    archive = { source = "hashicorp/archive", version = "~> 2.4" }
  }

  # Remote state. Values come from backend.hcl (see backend.hcl.example and the README bootstrap step).
  backend "s3" {}
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { project = "claude-connectors", component = var.name, managed_by = "terraform" }
  }
}
