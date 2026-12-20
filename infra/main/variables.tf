variable "region" {
  type    = string
  default = "us-east-1"
}

variable "name" {
  type        = string
  default     = "sports-schedule"
  description = "Prefijo de todos los recursos."
}
