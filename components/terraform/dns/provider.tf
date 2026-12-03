provider "aws" {
  region = var.region

  dynamic "assume_role" {
    for_each = var.assume_role_arn != null ? [var.assume_role_arn] : []
    content {
      role_arn = assume_role.value
    }
  }

  default_tags {
    tags = var.tags
  }
}

# The DNS (network) account: zones when multi_account_dns_delegation is on,
# external_zones with dns_account, and the records written into them. It signs
# in with the Atmos auth identity dns_account_profile_name names (Cloud Posse
# aws-dns-delegated's providers-dns-primary mixin: profile = the identity) or,
# kept for compatibility, by assuming dns_account_assume_role_arn; never both
# (variables.tf). With neither it uses this account's default credentials.
provider "aws" {
  alias   = "dns_account"
  region  = var.region
  profile = var.dns_account_profile_name

  dynamic "assume_role" {
    for_each = var.dns_account_assume_role_arn != null ? [var.dns_account_assume_role_arn] : []
    content {
      role_arn = assume_role.value
    }
  }

  default_tags {
    tags = var.tags
  }
}
