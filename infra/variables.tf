variable "name" {
  description = "Prefix for every resource."
  type        = string
  default     = "pipelineai"
}

variable "region" {
  description = "AWS region. us-east-1 is close to GitHub's API."
  type        = string
  default     = "us-east-1"
}

variable "alert_email" {
  description = "Receives failure alarms and budget warnings."
  type        = string
}

variable "monthly_budget_usd" {
  description = "Emails you at 80% of this. It warns; it does not stop spending."
  type        = string
  default     = "5"
}
