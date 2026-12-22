variable "region" {
  type    = string
  default = "us-east-1"
}

variable "name" {
  description = "Base name for all resources and the SSM parameter path."
  type        = string
  default     = "claude-connectors"
}

variable "allowed_repos" {
  description = "GitHub connector: owner/name of every repo it may touch."
  type        = list(string)
  default     = ["adambaldwin1st/fpl-ultimate-api", "adambaldwin1st/fpl-ultimate-frontend"]
}

variable "write_branch" {
  description = "GitHub connector: the only branch it may write to. Must never be a default branch."
  type        = string
  default     = "spec"
}

variable "write_path_prefixes" {
  description = "GitHub connector: folders it may write under."
  type        = list(string)
  default     = ["docs/"]
}

variable "log_retention_days" {
  type    = number
  default = 30
}
