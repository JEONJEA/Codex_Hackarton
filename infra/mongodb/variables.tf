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
variable "github_owner_id" {
  description = "Immutable numeric GitHub owner ID used by repositories created after 2026-07-15."
  type        = string
  default     = "165791475"
}
variable "github_repository_id" {
  description = "Immutable numeric GitHub repository ID used by repositories created after 2026-07-15."
  type        = string
  default     = "1411123965"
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
variable "mongodb_client_cidr" {
  description = "Single trusted API egress IPv4 CIDR allowed to connect to MongoDB, e.g. 203.0.113.25/32. Leave null to keep MongoDB closed to external clients."
  type        = string
  default     = null
  nullable    = true
  validation {
    condition     = var.mongodb_client_cidr == null || (can(cidrnetmask(var.mongodb_client_cidr)) && try(tonumber(split("/", var.mongodb_client_cidr)[1]) >= 24, false))
    error_message = "Set a trusted IPv4 CIDR no broader than /24; a single API address with /32 is recommended."
  }
}
