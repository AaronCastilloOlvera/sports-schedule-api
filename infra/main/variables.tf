variable "region" {
  type    = string
  default = "us-east-1"
}

variable "name" {
  type        = string
  default     = "sports-schedule"
  description = "Prefijo de todos los recursos."
}

variable "local_dev_origin" {
  type        = string
  default     = "http://localhost:5173"
  description = "Origen del front en desarrollo, permitido en el CORS del API."
}

variable "jobs_enabled" {
  type        = bool
  default     = false
  description = "Prende los horarios de los jobs (live cada 5 min y pipeline nocturno). Apagar el JobOrchestrator de Railway el mismo día."
}
