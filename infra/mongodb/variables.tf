variable "aws_region" {
  type    = string
  default = "ap-northeast-2"
}
variable "project_name" {
  type    = string
  default = "appliance-mongodb"
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,30}$", var.project_name))
    error_message = "Use 3-31 lowercase letters, digits and hyphens."
  }
}
variable "github_repository" {
  type    = string
  default = "JEONJEA/Codex_Hackerton"
  validation {
    condition     = can(regex("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", var.github_repository))
    error_message = "Use GitHub OWNER/REPOSITORY."
  }
}
variable "github_branch" {
  type    = string
  default = "main"
}
variable "github_oidc_provider_arn" {
  description = "Existing GitHub OIDC provider ARN, or null to create one (one per AWS account)."
  type        = string
  default     = null
}
variable "instance_type" {
  type    = string
  default = "t3.small"
  validation {
    condition     = contains(["t3.small", "t3.medium", "t3.large"], var.instance_type)
    error_message = "Use a supported x86_64 T3 instance. The image is built for linux/amd64."
  }
}
variable "data_volume_size" {
  type    = number
  default = 20
  validation {
    condition     = var.data_volume_size >= 20 && floor(var.data_volume_size) == var.data_volume_size
    error_message = "Data volume must be at least 20 GiB."
  }
}
