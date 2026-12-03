variable "region" {
  type        = string
  description = "AWS region"

  validation {
    condition     = can(regex("^[a-z]{2}(-[a-z]+)+-\\d+$", var.region))
    error_message = "The region must be a valid AWS region name (e.g., us-east-1, eu-west-1)."
  }
}

variable "assume_role_arn" {
  type        = string
  description = "ARN of the IAM role to assume for the main account"
  default     = null
}

# The two DNS-account credential inputs below read by provider.tf: their
# descriptions and messages say "the DNS-account provider", never the provider's
# address. Checkov 3.3.21 parses that address in a string as a reference, so
# the provider and its own input reference each other, and CKV2_AWS_39 then
# loses dns_account_zones' link to aws_route53_query_log.dns_account_query_logging
# (E4f5b; the zone is still query-logged, as query_logging.tftest.hcl shows).
variable "dns_account_assume_role_arn" {
  type        = string
  description = "ARN of the IAM role the DNS-account provider assumes (if using multi-account setup). Exclusive with dns_account_profile_name."
  default     = null
}

variable "dns_account_profile_name" {
  type        = string
  description = "AWS profile the DNS-account provider signs in with: the Atmos auth identity settings.dns.profile (dns-primary), as Cloud Posse aws-dns-delegated's providers-dns-primary mixin sets dns_primary_profile_name. Exclusive with dns_account_assume_role_arn."
  default     = null

  validation {
    condition     = var.dns_account_profile_name == null || (try(trimspace(var.dns_account_profile_name), "") != "" && var.dns_account_assume_role_arn == null)
    error_message = "Set at most one of dns_account_profile_name and dns_account_assume_role_arn (the DNS-account provider signs in one way); dns_account_profile_name must not be empty."
  }
}

variable "root_domain" {
  type        = string
  description = "The root domain name (e.g., example.com)"

  validation {
    condition     = can(regex("^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]{2,}\\.?$", var.root_domain))
    error_message = "root_domain must be a valid lowercase DNS domain name (e.g., example.com)."
  }
}

variable "create_root_zone" {
  type        = bool
  description = "Whether to create the root zone (set to false if the zone already exists)"
  default     = false
}

variable "multi_account_dns_delegation" {
  type        = bool
  description = "Whether to create delegations across accounts (true if DNS managed in a separate account)"
  default     = false

  validation {
    condition     = !var.multi_account_dns_delegation || var.dns_account_profile_name != null || var.dns_account_assume_role_arn != null
    error_message = "multi_account_dns_delegation needs dns_account_profile_name or dns_account_assume_role_arn; without either the DNS-account provider is this account, and the public zones would land here."
  }
}

variable "zones" {
  type = map(object({
    name                 = string
    comment              = optional(string, "Managed by Terraform")
    force_destroy        = optional(bool, false)
    delegation_set_id    = optional(string)
    enable_health_checks = optional(bool, true)
    default_ttl          = optional(number, 300)
    enable_query_logging = optional(bool, false)
    query_logging_config = optional(map(string), {})
    vpc_associations     = optional(list(string), [])
    tags                 = optional(map(string), {})
    # Key of another public zone in this map. The component writes this
    # zone's NS record (record id delegation_<key>) into it, delegating the
    # subdomain.
    parent_zone = optional(string)
  }))
  description = "Map of Route53 zones to create"
  default     = {}

  validation {
    condition = alltrue([
      for k, z in var.zones : z.parent_zone == null || (
        z.parent_zone != k
        && contains(keys(var.zones), coalesce(z.parent_zone, "-"))
        && endswith(trimsuffix(lower(z.name), "."), ".${trimsuffix(lower(try(var.zones[z.parent_zone].name, "")), ".")}")
        && length(z.vpc_associations) == 0
        && length(try(var.zones[z.parent_zone].vpc_associations, [])) == 0
      )
    ])
    error_message = "parent_zone must be the key of another public zone in zones, and this public zone's name must be below that zone's name."
  }

  validation {
    condition = alltrue([
      for z in values(var.zones) : !(z.enable_query_logging && length(z.vpc_associations) > 0)
    ])
    error_message = "enable_query_logging is only supported for public zones; private zones (with vpc_associations) need Route53 Resolver query logging instead."
  }

  # Route53 only logs to a us-east-1 log group in the zone's own account, and a
  # CloudWatch Logs CMK must be in the log group's region.
  validation {
    condition = alltrue(flatten([
      for z in values(var.zones) : [
        for key, value in z.query_logging_config : (
          key == "cloudwatch_log_group_arn" ? can(regex("^arn:aws[a-z-]*:logs:us-east-1:[0-9]{12}:log-group:[^:*]+$", value)) :
          key == "kms_key_id" ? can(regex("^arn:aws[a-z-]*:kms:us-east-1:[0-9]{12}:key/[^:]+$", value)) :
          key == "retention_days" ? contains(["0", "1", "3", "5", "7", "14", "30", "60", "90", "120", "150", "180", "365", "400", "545", "731", "1096", "1827", "2192", "2557", "2922", "3288", "3653"], value) :
          false
        )
      ]
    ]))
    error_message = "query_logging_config keys are cloudwatch_log_group_arn (a us-east-1 log group ARN without :*), kms_key_id (a us-east-1 KMS key ARN) and retention_days (a CloudWatch Logs retention value)."
  }
}

variable "external_zones" {
  type = map(object({
    zone_id              = optional(string)
    name                 = optional(string)
    dns_account          = optional(bool, false)
    dnssec_enabled       = optional(bool, false)
    enable_query_logging = optional(bool, false)
    parent_zone          = optional(string)
  }))
  description = "Public zones another component creates (e.g. a vendored Cloud Posse aws-dns-delegated or aws-dns-primary zone, which have no DNSSEC or query logging), keyed like zones and found by zone_id or, failing that, by name lookup; dns_account looks it up through the DNS-account provider. records.<id>.zone_name may name one. dnssec_enabled signs it as dnssec_enabled signs this instance's own zones (needs that set too; its DS lands in ds_records, and parent_zone, a zones or external_zones key, gets a delegation_ds_<key> DS record; the owner writes the NS). enable_query_logging logs it to a log group this component creates, as zones.<key>.enable_query_logging. A zone takes one query logging config, so its owner must not log it as well."
  default     = {}
  nullable    = false

  validation {
    condition = alltrue([
      for z in values(var.external_zones) : (z.zone_id == null) != (z.name == null) && (
        z.zone_id != null ? can(regex("^Z[A-Z0-9]{1,32}$", z.zone_id)) : can(regex("^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]{2,}\\.?$", z.name))
      )
    ])
    error_message = "Each external_zones entry sets exactly one of zone_id (a Route53 hosted zone id, e.g. Z0123456789ABCDEFGHIJ) and name (a lowercase DNS name)."
  }

  validation {
    condition     = length(setintersection(keys(var.external_zones), keys(var.zones))) == 0
    error_message = "external_zones keys must differ from zones keys: records, signing and query logging find a zone by its key."
  }

  validation {
    condition = alltrue([
      for k, z in var.external_zones : z.parent_zone == null || (z.dnssec_enabled && z.parent_zone != k && contains(concat(keys(var.zones), keys(var.external_zones)), coalesce(z.parent_zone, "-")) && length(try(var.zones[z.parent_zone].vpc_associations, [])) == 0)
    ])
    error_message = "external_zones.<key>.parent_zone must be another public zones key or an external_zones key, on an entry with dnssec_enabled: it receives the zone's DS record (a private zone is never in the chain of trust)."
  }

  validation {
    condition     = var.dns_account_assume_role_arn != null || var.dns_account_profile_name != null || alltrue([for z in values(var.external_zones) : z.dns_account == false])
    error_message = "external_zones.<key>.dns_account needs dns_account_profile_name or dns_account_assume_role_arn; without either the DNS-account provider is this account."
  }

  validation {
    condition     = var.dnssec_enabled || alltrue([for z in values(var.external_zones) : z.dnssec_enabled == false])
    error_message = "external_zones.<key>.dnssec_enabled needs the instance's dnssec_enabled: its key and the ds_records output follow that input."
  }
}

variable "dnssec_enabled" {
  type        = bool
  description = "Whether to sign every public zone this instance creates (the root zone and zones without vpc_associations) with DNSSEC: a us-east-1 ECC_NIST_P256 KMS key per account and a key-signing key per zone, as Cloud Posse dns-delegated's dnssec_enabled (default false there too). The chain of trust needs each zone's ds_records output added at its registrar or parent zone. The key lives in us-east-1, so a GDPR-scoped (EU) stack keeps it off."
  default     = false
  nullable    = false
}

variable "dnssec_ds_enabled" {
  type        = bool
  description = "Whether this instance publishes DS records for its signed zones: the automatic delegation_ds_<key> record of a parent_zone subzone and the ds_records output other instances read. Null follows dnssec_enabled. Turning DNSSEC off takes two applies: dnssec_ds_enabled = false (DS gone), wait out the DS TTL, then dnssec_enabled = false; signing off with a DS still published makes validating resolvers fail the zone."
  default     = null

  validation {
    condition     = !(coalesce(var.dnssec_ds_enabled, false) && !var.dnssec_enabled)
    error_message = "dnssec_ds_enabled needs dnssec_enabled: a DS record for an unsigned zone breaks it for validating resolvers."
  }
}

variable "query_logging_name" {
  type        = string
  description = "Suffix of the account-wide Route53 query logging resource policy and KMS key alias names (route53-query-logging-<suffix>, alias/route53-query-logs-<suffix>). Null derives it from the alphabetically first query-logged zone name, which renames and replaces both when a zone that sorts earlier is added: set it once the zones are settled to pin the names. Resource policies and aliases are per account, so instances sharing an account (network/main, network/services) need different values."
  default     = null

  validation {
    condition     = var.query_logging_name == null || can(regex("^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$", coalesce(var.query_logging_name, "-")))
    error_message = "query_logging_name must be lowercase letters, digits and hyphens (1-64 characters, not starting or ending with a hyphen)."
  }
}

variable "query_log_retention_in_days" {
  type        = number
  description = "Days CloudWatch Logs keeps the query log groups this component creates; zones.<key>.query_logging_config.retention_days overrides it per zone. 7 matches eks's cluster_log_retention_period default (owner decision); prod pins 90."
  default     = 7

  validation {
    condition     = contains([0, 1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922, 3288, 3653], var.query_log_retention_in_days)
    error_message = "query_log_retention_in_days must be a CloudWatch Logs retention value (0 = never expire, 1, 3, 5, 7, 14, 30, ...)."
  }
}

variable "delegation_ttl" {
  type        = number
  description = "TTL in seconds of the NS records that zones.<key>.parent_zone writes into the parent zone. 30 matches Cloud Posse dns-delegated, so a re-created subzone's new name servers propagate within seconds; raise it (AWS suggests up to 172800) once the delegation is stable."
  default     = 30
  nullable    = false

  validation {
    condition     = var.delegation_ttl >= 0 && var.delegation_ttl <= 2147483647 && floor(var.delegation_ttl) == var.delegation_ttl
    error_message = "delegation_ttl must be a whole number of seconds between 0 and 2147483647."
  }
}

variable "records" {
  type = map(object({
    zone_name = string
    name      = string
    type      = string
    ttl       = optional(number)
    records   = optional(list(string), [])
    # Typed so evaluate_target_health stays a bool and the alias shape is
    # declared; map(any) coerced every value to a string.
    alias = optional(object({
      name                   = string
      zone_id                = string
      evaluate_target_health = optional(bool, true)
    }))
    health_check_id                  = optional(string)
    set_identifier                   = optional(string)
    weighted_routing_policy          = optional(map(number))
    latency_routing_policy           = optional(map(string))
    geolocation_routing_policy       = optional(map(string))
    failover_routing_policy          = optional(map(string))
    multivalue_answer_routing_policy = optional(bool)
  }))
  description = "Map of Route53 records to create"
  default     = {}

  validation {
    condition = alltrue([
      for r in var.records : contains(["A", "AAAA", "CAA", "CNAME", "DS", "HTTPS", "MX", "NAPTR", "NS", "PTR", "SOA", "SPF", "SRV", "SSHFP", "SVCB", "TLSA", "TXT"], r.type)
    ])
    error_message = "Each record type must be a valid Route53 record type (A, AAAA, CNAME, MX, TXT, ...)."
  }
}

variable "health_checks" {
  type = map(object({
    name               = string
    fqdn               = optional(string)
    ip_address         = optional(string)
    port               = optional(number)
    type               = string # "HTTP", "HTTPS", "HTTP_STR_MATCH", "HTTPS_STR_MATCH", "TCP", "CALCULATED"
    resource_path      = optional(string)
    search_string      = optional(string)
    request_interval   = optional(number, 30)
    failure_threshold  = optional(number, 3)
    measure_latency    = optional(bool, true)
    invert_healthcheck = optional(bool, false)
    enable_sns         = optional(bool, false)
    sns_topic_arn      = optional(string)
    regions            = optional(list(string), ["us-east-1", "us-west-1", "eu-west-1"])
    tags               = optional(map(string), {})
  }))
  description = "Map of Route53 health checks to create"
  default     = {}

  validation {
    condition = alltrue([
      for hc in var.health_checks : contains(["HTTP", "HTTPS", "HTTP_STR_MATCH", "HTTPS_STR_MATCH", "TCP", "CALCULATED", "CLOUDWATCH_METRIC", "RECOVERY_CONTROL"], hc.type)
    ])
    error_message = "Each health check type must be one of HTTP, HTTPS, HTTP_STR_MATCH, HTTPS_STR_MATCH, TCP, CALCULATED, CLOUDWATCH_METRIC, RECOVERY_CONTROL."
  }
}

variable "delegation_sets" {
  type = map(object({
    name           = string
    reference_name = string
  }))
  description = "Map of Route53 delegation sets"
  default     = {}
}

variable "traffic_policies" {
  type = map(object({
    name     = string
    comment  = optional(string)
    document = string
  }))
  description = "Map of Route53 traffic policies"
  default     = {}
}

variable "vpc_dns_resolution" {
  type = map(object({
    vpc_id           = string
    vpc_region       = optional(string)
    associated_zones = list(string)
  }))
  description = "Map of VPC associations for private hosted zones"
  default     = {}
}

variable "tags" {
  type        = map(string)
  description = "Common tags to apply to all resources"
  default     = {}
}
