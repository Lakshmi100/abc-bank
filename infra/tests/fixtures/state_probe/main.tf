# terraform_data is built into Terraform: it creates nothing in AWS and costs
# nothing. The local-exec sleep keeps an apply running, so the state lock is
# held long enough for a second run to collide with it (AC3).
resource "terraform_data" "probe" {
  input            = var.revision
  triggers_replace = [var.revision]

  provisioner "local-exec" {
    command = "sleep ${var.hold_seconds}"
  }
}
