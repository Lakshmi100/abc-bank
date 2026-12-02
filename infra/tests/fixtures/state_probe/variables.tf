variable "revision" {
  description = "Value stored in the probe resource. Changing it changes the state (AC4) and replaces the probe, which re-runs the sleep."
  type        = string
  default     = "1"
}

variable "hold_seconds" {
  description = "Seconds the apply sleeps while it holds the state lock (AC3). 0 means no wait."
  type        = number
  default     = 0
}
