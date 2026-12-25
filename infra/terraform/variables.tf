variable "hcloud_token" {
  description = "Hetzner Cloud API token with read and write access"
  type        = string
  sensitive   = true
}

variable "name" {
  description = "Name prefix for every resource"
  type        = string
  default     = "dobriy-manager"
}

variable "location" {
  description = "Hetzner location: nbg1, fsn1, hel1, ash, hil or sin"
  type        = string
  default     = "nbg1"
}

variable "server_type" {
  description = "Server type; cx33 (4 vCPU, 8 GB) is the smallest that fits the bot, Airflow and monitoring"
  type        = string
  default     = "cx33"
}

variable "image" {
  description = "Operating system image"
  type        = string
  default     = "ubuntu-24.04"
}

variable "ssh_public_key" {
  description = "Public SSH key for the admin and deploy user"
  type        = string
}

variable "admin_cidrs" {
  description = "Networks allowed to reach SSH, for example your home IP as 203.0.113.7/32"
  type        = list(string)

  validation {
    condition     = length(var.admin_cidrs) > 0
    error_message = "Set at least one network for SSH access."
  }
}

variable "volume_size" {
  description = "Size in GB of the data volume that holds Docker data, the database and backups"
  type        = number
  default     = 40
}

variable "enable_backups" {
  description = "Hetzner daily server backups, 7 kept, plus 20% of the server price"
  type        = bool
  default     = true
}
