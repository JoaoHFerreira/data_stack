# tflint --init installs the plugin (CI); offline: scripts/install-tools.sh does it.
config {
  call_module_type = "local"
}

plugin "terraform" {
  enabled = true
  preset  = "all"
}

plugin "aws" {
  enabled = true
  version = "0.50.0"
  source  = "github.com/terraform-linters/tflint-ruleset-aws"
}

# Root modules (envs, aws_stack) pin the providers their child modules use, so the lock file
# and the version constraints live in one place.
rule "terraform_unused_required_providers" {
  enabled = false
}
