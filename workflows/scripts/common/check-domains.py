#!/usr/bin/env python3
"""Check that every DNS name sits inside the Route 53 zone it is written to.

Reads `atmos describe stacks --process-functions=false --format json` on stdin.
For each enabled, non-abstract instance, by root module:
  - dns: records.<id>.zone_name must be a key of zones, and records.<id>.name
    must be that zone's name or a name below it;
  - acm: the domain_name and every subject_alternative_names entry of each
    DNS-validated certificate (a leading `*.` removed) must be the zone's name
    or below it: ACM's validation records for those names go into zone_id. A
    certificate with process_domain_validation_options false writes no record:
    each of its names (x and *.x share one) must instead be carried by a
    processed DNS certificate of an acm instance in its dependencies.components,
    in the same account (settings.environment.account), whose record it waits on;
    an instance on either side with no account is an error (fail closed);
  - apigateway: domain_name, when domain_name and zone_id are both set (the
    custom domain's alias record goes into zone_id); and when certificate_arn
    reads `!terraform.state <acm instance> .certificate_arns.<key>`, that
    certificate's domain_name or a SAN must cover domain_name (exactly, or as a
    `*.` wildcard of exactly one label). A literal certificate_arn cannot be
    followed offline: it is reported as a warning, not checked.
An acm/apigateway zone_id must be `!terraform.state <dns instance> [<stack>]
.zone_ids.<key>`. With --process-functions=false it stays symbolic, so it is
resolved by following it to that deployable dns instance's zones.<key>.name, or its
external_zones.<key> (by name, or its own zone_id followed the same way): zone_ids maps those too.
A literal zone id cannot be resolved offline: it is reported as a warning, not
checked.
A name written into a public zone must not also fall inside a more specific
public zone of the same stack (data.services.<domain> belongs to the
data.services zone, not to services.<domain>): once that zone is delegated,
the record in the parent zone is never answered.
Every public zone below another public zone of the same stack must be
delegated from it: either zones.<key>.parent_zone names that parent zone in the
same dns instance, or the parent zone has an NS record for the zone's name
whose records read `!terraform.state <child dns instance> .zone_name_servers.<key>`.
A stack's top-level public zone is delegated from outside the stack (manual).
Vendored zones are public zones too: aws-dns-primary domain_names (roots, never below a
stack zone) and aws-dns-delegated <subdomain>.<zone_name> (unless private), which writes its
own NS record into zone_name: a deployable public zone of some stack and, in its own stack,
its closest parent. A zone_id may read an aws-dns-delegated .default_dns_zone_id (its first
zone), and a dns record's zone_name may be an external_zones key (by name or such a zone_id).
A public zone name is held once per stack, and an aws-dns-delegated zone by one stack.
CloudWatch Logs allows 10 account-scoped resource policies per region and account: per
account (settings.environment.account) and region, the ones the house components create
(a query-logging dns instance: one in us-east-1 for its own zones, one for its DNS-account
zones; a logging waf with manage_log_resource_policy: one in its region, us-east-1 for
CLOUDFRONT; an unset bool takes its Terraform default, true) stay within LOG_POLICY_LIMIT. A
DNS-account policy counts in settings.dns.stack's account (settings.environment.account) with
dns_account_profile_name (the identity chains into a role there; a settings.dns.stack without one
account fails), in the account dns_account_assume_role_arn's id names (via
settings.account_map.full_account_map or settings.environment.account_id: an unknown id fails,
an id several names share counts in each), or in the instance's own account with neither.
Fixture stacks are never deployed and not counted. Two dns instances of one account whose
query-logging policies (route53-query-logging-<suffix>: query_logging_name, else the first
query-logged zone) would share a name fail too.
Cloud Posse ships aws-dns-primary/aws-dns-delegated zones unsigned and unlogged (the reason of
their CKV2_AWS_38/39 entries in scripts/check-checkov-allowlist.py), so every deployable one
(public) must be an external_zones entry (by name, or a zone_id following to it) of a deployable
dns instance of its stack with dnssec_enabled (and the instance's dnssec_enabled) and
enable_query_logging, and no zone of an instance. Those instances, and aws-iam-role, run without
account-map (Cloud Posse Evolution 4): account_map_enabled false. A deployable aws-dns-delegated's
aws.primary is Cloud Posse's providers-dns-primary mixin (profile = dns_primary_profile_name): that
var must be settings.dns.profile and the instance must carry auth.identities.<settings.dns.profile>.required,
so Atmos signs it in as that identity, which CI chains into the derived dns_arn (ci-apply-role-arn.py;
check-auth-defaults.py holds the identity). A dns_primary_profile_name or dns_account_profile_name set on
any instance, disabled too, must be settings.dns.profile. Its apply-kind role, the deployable
aws-iam-role/dns-apply-<settings.context.stage> in settings.dns.stack, must be of this stage's account,
with a policy that lets it write the zone's NS records (route53:ChangeResourceRecordSetsNormalizedRecordNames, counted from
Allow statements only), and its CI plans' aws-iam-role/dns-plan-<stage> there must be deployable. Every
other DNS consumer (ci-apply-role-arn.py is_dns_consumer: a house dns with dns_account_assume_role_arn or
dns_account_profile_name, or a component requiring the DNS identity) needs both kinds' roles derivable
too, or the derive fails. A deployable house dns must not set dns_account_assume_role_arn: ci-plan
would assume the apply role, which trusts only *-ci-apply, so its plans fail; dns_account_profile_name
(the DNS identity, the plan or apply role by job) is the path. A disabled instance may keep it.
Every DNS role is checked on its own, consumer or not: a non-abstract aws-iam-role/dns-* instance, or a
deployable aws-iam-role named *-dns-<plan|apply>-* in any case, must be aws-iam-role/dns-<kind>-<stage>
whose role name ends with dns-<kind>-<stage>, with settings.dns.delegated_stage the stage of an
aws-dns-delegated instance and a workload account of settings.account_map.full_account_map, and trust
only that account. A plan role allows Route 53 Get*/List* only and limits aws:PrincipalArn to that
account's <tenant>-*-ci-plan roles; an apply role allows only those reads plus
route53:ChangeResourceRecordSets limited to the names {<stage>.<apex>} and types within {NS, DS}, and
limits it to <tenant>-*-ci-apply and OrganizationAccountAccessRole. managed_policy_arns, assume_role_policy and the
GitHub/EKS OIDC trusts would bypass all of it, so any of them set fails. No zone in a
settings.dns.stack may be private: the plan roles read every zone of that account.
Exits 1 on any violation.
"""
import fnmatch
import importlib.util
import json
import pathlib
import re
import sys
from typing import NamedTuple, Optional

_spec = importlib.util.spec_from_file_location(
    "check_dependencies", pathlib.Path(__file__).with_name("check-dependencies.py")
)
check_dependencies = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_dependencies)
# The null-label name rule has one copy: the CI role ARNs' (ci-apply-role-arn.py).
_spec = importlib.util.spec_from_file_location(
    "ci_apply_role_arn", pathlib.Path(__file__).with_name("ci-apply-role-arn.py")
)
ci_apply_role_arn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci_apply_role_arn)
# The core accounts' one copy (every other static-map key is a workload account).
_spec = importlib.util.spec_from_file_location(
    "check_first_deploy_inputs", pathlib.Path(__file__).with_name("check-first-deploy-inputs.py")
)
first_deploy_inputs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(first_deploy_inputs)


# Cloud Posse's vendored DNS components (components/terraform/<kind>).
PRIMARY, DELEGATED = "aws-dns-primary", "aws-dns-delegated"


class Zone(NamedTuple):
    instance: str
    key: str
    name: str
    config: dict

    @property
    def label(self) -> str:
        return f"{self.instance} zone {self.key}"


def dicts(value) -> dict:
    """The dict entries of a map (null or malformed entries skipped)."""
    return {k: v for k, v in (value or {}).items() if isinstance(v, dict)} if isinstance(value, dict) else {}


def flag_on(value, where: str = "a boolean var") -> bool:  # located by flag_errors() beforehand
    """Whether Terraform reads value as a true bool: unset is off, "true"/"false" strings are read, else ValueError."""
    return ci_apply_role_arn.flag(value, where, False) is True


def normalize(name: str) -> str:
    """Lower-case, no trailing dot, no leading wildcard label."""
    name = name.strip().lower().rstrip(".")
    return name[2:] if name.startswith("*.") else name


def in_zone(name: str, zone: str) -> bool:
    name, zone = normalize(name), normalize(zone)
    return name == zone or name.endswith("." + zone)


def covers(pattern: str, name: str) -> bool:
    """Whether a certificate name covers name: exactly, or `*.` for exactly one label."""
    pattern, name = pattern.strip().lower().rstrip("."), name.strip().lower().rstrip(".")
    if pattern == name:
        return True
    if not pattern.startswith("*."):
        return False
    label, _, rest = name.partition(".")
    return bool(label) and label != "*" and rest == pattern[2:]


def state_reference(stacks: dict, stack_name: str, value, output: str, module: str, keyed: bool = True):
    """Follow `!terraform.state <instance> [<stack>] .<output>.<key>` to (instance name, target, key).

    None for a value that is not a state reference; a str when it cannot be followed.
    """
    if not isinstance(value, str) or not value.startswith(check_dependencies.FUNCTIONS):
        return None
    refs = list(check_dependencies.references(value))
    if not refs:
        return f"`{value}` is not a !terraform.state reference this check understands"
    component, stack = refs[0]
    tokens = value.split()[2:]
    if stack is not None:
        tokens = tokens[1:]
    expression = " ".join(tokens).strip("'\"")
    key = r'(?:\.(?P<bare>[A-Za-z0-9_-]+)|\["(?P<quoted>[^"]+)"\])' if keyed else ""
    match = re.match(rf"^\.{output}{key}$", expression)
    if match is None:
        return f"`{value}` does not read .{output}{'.<key>' if keyed else ''} of a {module} instance"
    target_stack = stack or stack_name
    target = stacks.get(target_stack, {}).get("components", {}).get("terraform", {}).get(component)
    if target is None:
        return f"`{value}` reads {component} in {target_stack}, which does not exist"
    if not check_dependencies.is_deployable(target):
        return f"`{value}` reads {component}, which is abstract or disabled"
    if check_dependencies.module_name(component, target) != module:
        return f"`{value}` reads {component}, which is not a {module} instance"
    return component, target, (match.group("bare") or match.group("quoted")) if keyed else None


def resolve_zone(stacks: dict, stack_name: str, zone_id, depth: int = 0) -> tuple[Optional[dict], Optional[str]]:
    """(zone, None), or (None, why it cannot be resolved), or (None, None) for a literal id."""
    ref = state_reference(stacks, stack_name, zone_id, "default_dns_zone_id", DELEGATED, keyed=False)
    if isinstance(ref, str) and "does not read" not in ref:
        return None, ref
    if isinstance(ref, tuple):
        first = next(iter(cp_zones(ref[0], ref[1], private=True)), None)
        if first is None:
            return None, f"reads {ref[0]} .default_dns_zone_id, but {ref[0]} has no zone_config entry"
        if not is_public(first.config):
            return None, f"reads {ref[0]} .default_dns_zone_id, a private zone (dns_private_zone_enabled)"
        return first.config, None
    ref = state_reference(stacks, stack_name, zone_id, "zone_ids", "dns")
    if ref is None or isinstance(ref, str):
        return None, ref
    component, target, key = ref
    zone = dicts((target.get("vars") or {}).get("zones")).get(key) or {}
    if isinstance(zone.get("name"), str):
        return zone, None
    # zone_ids maps external_zones keys too (dns outputs.tf): follow the entry, in the target's stack.
    external = dicts((target.get("vars") or {}).get("external_zones")).get(key)
    if external is not None and depth < 2:
        if isinstance(external.get("name"), str):
            return {"name": external["name"]}, None
        target_stack = next(iter(check_dependencies.references(zone_id)))[1] or stack_name
        return resolve_zone(stacks, target_stack, external.get("zone_id"), depth + 1)
    return None, f"reads {component} .zone_ids.{key}, but {component} has no zone {key!r}"


def is_public(zone: dict) -> bool:
    """A zone with no vpc_associations is public (the dns component's rule)."""
    return not zone.get("vpc_associations")


def cp_zones(name: str, instance: dict, private: bool = False) -> list[Zone]:
    """The zones of an aws-dns-primary or aws-dns-delegated instance (its private ones only with private)."""
    module, variables = check_dependencies.module_name(name, instance), instance.get("vars") or {}
    if module == PRIMARY:
        return [Zone(name, d, d, {"name": d, "kind": PRIMARY}) for d in variables.get("domain_names") or [] if isinstance(d, str)]
    is_private = flag_on(variables.get("dns_private_zone_enabled"))
    if module != DELEGATED or (is_private and not private):
        return []
    return [
        Zone(name, z["subdomain"], f"{z['subdomain']}.{z['zone_name']}", {
            "name": f"{z['subdomain']}.{z['zone_name']}", "kind": DELEGATED, "zone_name": z["zone_name"],
            "vpc_associations": ["private"] if is_private else [],
            "writes_ns": variables.get("create_root_delegation") is None or flag_on(variables["create_root_delegation"]),
        })
        for z in variables.get("zone_config") or []
        if isinstance(z, dict) and isinstance(z.get("subdomain"), str) and isinstance(z.get("zone_name"), str)
    ]


def public_zones(instances: dict) -> list[Zone]:
    """Every public zone of the stack's deployable dns, aws-dns-primary and aws-dns-delegated instances."""
    return [
        Zone(name, key, zone["name"], zone)
        for name, instance in sorted(instances.items())
        if check_dependencies.is_deployable(instance) and check_dependencies.module_name(name, instance) == "dns"
        for key, zone in sorted(dicts((instance.get("vars") or {}).get("zones")).items())
        if isinstance(zone.get("name"), str) and is_public(zone)
    ] + [z for name, i in sorted(instances.items()) if check_dependencies.is_deployable(i) for z in cp_zones(name, i)]


def record_zone(stacks: dict, stack_name: str, variables: dict, key, everywhere=None) -> tuple[Optional[dict], Optional[str]]:
    """The zone a dns record's zone_name names (zones, else external_zones), or (None, why)."""
    own = dicts(variables.get("zones")).get(key) or {}
    if isinstance(own.get("name"), str):
        return own, None
    external = dicts(variables.get("external_zones")).get(key)
    if external is None:
        return None, f"zone_name {key!r} is not a key of zones or external_zones"
    if isinstance(external.get("name"), str):
        if everywhere is not None and normalize(external["name"]) not in everywhere:
            return None, f"external_zones.{key}.name {external['name']} is no deployable public zone of any stack"
        return {"name": external["name"]}, None
    zone, problem = resolve_zone(stacks, stack_name, external.get("zone_id"))
    if zone is not None:
        return zone, None
    return None, f"external_zones.{key}.zone_id {problem or 'is a literal zone id: its records are not checked'}"


def parent_of(name: str, zones: list[Zone]) -> Optional[Zone]:
    """The most specific public zone strictly above name, if any."""
    above = [z for z in zones if normalize(z.name) != normalize(name) and in_zone(name, z.name)]
    return max(above, key=lambda z: len(normalize(z.name)), default=None)


def placement_error(name: str, zone: dict, zones: list[Zone], ns: bool = False) -> Optional[str]:
    """Why name does not belong in zone, or None.

    ns: an NS or DS record, which may sit at a subzone's apex in its parent (the delegation and,
    with DNSSEC, its DS record).
    """
    if not in_zone(name, zone["name"]):
        return f"{name} is not in its zone ({zone['name']})"
    if not is_public(zone):
        return None
    for other in zones:
        closer = normalize(other.name) != normalize(zone["name"]) and in_zone(other.name, zone["name"])
        delegation = ns and normalize(name) == normalize(other.name)
        if closer and in_zone(name, other.name) and not delegation:
            return f"{name} is in {zone['name']} but belongs to the more specific public zone {other.name} ({other.label})"
    return None


def dns_errors(stacks: dict, stack_name: str, where: str, variables: dict, zones: list[Zone], everywhere: set) -> tuple[list, list]:
    """(errors, warnings) of a dns instance's records."""
    errors, warnings = [], []
    for record_id, record in sorted(dicts(variables.get("records")).items()):
        name, zone_key = record.get("name"), record.get("zone_name")
        if not isinstance(name, str):
            continue
        zone, problem = record_zone(stacks, stack_name, variables, zone_key, everywhere)
        if zone is None:
            literal = problem and problem.endswith("not checked")
            (warnings if literal else errors).append(f"{where} record {record_id}: {problem}")
            continue
        problem = placement_error(name, zone, zones, ns=str(record.get("type", "")).upper() in ("NS", "DS"))
        if problem:
            errors.append(f"{where} record {record_id} (zone {zone_key}): {problem}")
    return errors, warnings


def cp_delegation_error(zone: Zone, parent: Optional[Zone], everywhere: set) -> Optional[str]:
    """Why a vendored zone is not delegated as its kind delegates, or None."""
    if zone.config["kind"] == PRIMARY:
        return None if parent is None else f"an {PRIMARY} zone is a root, but sits below {parent.name} ({parent.label})"
    target = zone.config["zone_name"]
    if not zone.config["writes_ns"]:
        return None if parent is None else f"is below {parent.name} ({parent.label}) but sets create_root_delegation: false"
    if normalize(target) not in everywhere:
        return f"writes its NS record into zone_name {target}, which no deployable public zone of any stack holds"
    if parent is not None and normalize(parent.name) != normalize(target):
        return f"writes its NS record into {target}, but its closest parent zone in the stack is {parent.name} ({parent.label})"
    return None


def delegation_errors(stacks: dict, stack_name: str, zones: list[Zone], everywhere: set = frozenset()) -> list[str]:
    """Every public zone below another public zone of the stack is delegated from it."""
    instances = stacks[stack_name].get("components", {}).get("terraform", {})
    errors = []
    for zone in zones:
        parent = parent_of(zone.name, zones)
        where = f"{stack_name}: {zone.label} ({zone.name})"
        if "kind" in zone.config:
            problem = cp_delegation_error(zone, parent, everywhere)
            errors += [f"{where} {problem}"] if problem else []
            continue
        declared = zone.config.get("parent_zone")
        if parent is None:
            if declared is not None:
                errors.append(f"{where}: parent_zone {declared!r} but no public zone of the stack is above it")
            continue
        if declared is not None:
            if (parent.instance, parent.key) != (zone.instance, declared):
                errors.append(f"{where}: parent_zone {declared!r}, but its parent zone is {parent.name} ({parent.label})")
            continue
        # The NS record may sit in any dns instance whose record zone is the parent zone
        # (its own zones.<key>, or an external_zones entry naming a vendored zone).
        found = []
        for writer, spec in sorted(instances.items()):
            if not check_dependencies.is_deployable(spec) or check_dependencies.module_name(writer, spec) != "dns":
                continue
            variables = spec.get("vars") or {}
            for record_id, record in sorted(dicts(variables.get("records")).items()):
                if str(record.get("type", "")).upper() != "NS" or not isinstance(record.get("name"), str):
                    continue
                target, _ = record_zone(stacks, stack_name, variables, record.get("zone_name"))
                if target and normalize(target["name"]) == normalize(parent.name) and normalize(record["name"]) == normalize(zone.name):
                    found.append((f"{writer} {record_id}", record.get("records")))
        want = f"!terraform.state {zone.instance} .zone_name_servers.{zone.key}"
        if not found:
            same = f", or set zones.{zone.key}.parent_zone: {parent.key}" if parent.instance == zone.instance else ""
            errors.append(
                f"{where} is not delegated from its parent zone {parent.name} ({parent.label}): "
                f"add an NS record there whose records are `{want}`{same}"
            )
            continue
        for record_id, values in found:
            ref = state_reference(stacks, stack_name, values, "zone_name_servers", "dns")
            if not isinstance(ref, tuple) or (ref[0], ref[2]) != (zone.instance, zone.key):
                errors.append(
                    f"{where}: NS record {record_id} must read `{want}` (got {values!r})"
                )
    return errors


def is_dns(cert: dict) -> bool:
    return (cert.get("validation_method") or "DNS") == "DNS"


def processes(cert: dict) -> bool:
    """Whether an acm certificate writes its own validation records (the module's default: true)."""
    return cert.get("process_domain_validation_options") is not False


def cert_names(cert: dict) -> list[str]:
    return [n for n in [cert.get("domain_name")] + list(cert.get("subject_alternative_names") or []) if isinstance(n, str)]


def account_of(instance: dict):
    return ((instance.get("settings") or {}).get("environment") or {}).get("account")


def borrowed_validation_errors(stacks: dict, stack_name: str, instance: dict) -> list[str]:
    """Why a DNS certificate with process_domain_validation_options false has no record to wait on.

    Each of its names must be carried by a processed DNS certificate of an acm
    instance listed in this instance's dependencies.components, in the same
    account: ACM gives x and *.x the same validation CNAME, the same in every
    certificate of one account, so that instance's record validates it.
    Otherwise the apply waits 45 minutes for a record nobody writes.
    """
    unprocessed = [
        (key, cert) for key, cert in sorted(dicts((instance.get("vars") or {}).get("dns_domains")).items())
        if is_dns(cert) and not processes(cert)
    ]
    if not unprocessed:
        return []
    account = account_of(instance)
    owners, errors = {}, []
    # Fail closed: without both accounts the same-account rule cannot be shown to hold
    # (None == None would pass two instances that name no account).
    if not account:
        errors.append(
            "has no settings.environment.account: an unprocessed certificate's records come from a same-account "
            "acm instance, which cannot be checked without it"
        )
    for dep in (instance.get("dependencies") or {}).get("components") or []:
        if not isinstance(dep, dict) or not isinstance(dep.get("component"), str):
            continue
        dep_stack = dep.get("stack") or stack_name
        target = stacks.get(dep_stack, {}).get("components", {}).get("terraform", {}).get(dep["component"])
        if target is None or not check_dependencies.is_deployable(target):
            continue
        if check_dependencies.module_name(dep["component"], target) != "acm":
            continue
        label = f"{dep_stack} {dep['component']}"
        if not account_of(target):
            errors.append(
                f"depends on {label}, which has no settings.environment.account: ACM validation records are per "
                "account, so its records cannot be shown to validate these certificates"
            )
            continue
        if not account:
            continue  # reported above; carries nothing
        if account_of(target) != account:
            errors.append(
                f"depends on {label}, in account {account_of(target)!r}, not {account!r}: "
                "ACM validation records are per account, so its records cannot validate these certificates"
            )
            continue
        for cert in dicts((target.get("vars") or {}).get("dns_domains")).values():
            if is_dns(cert) and processes(cert):
                for n in cert_names(cert):
                    owners.setdefault(normalize(n), label)
    for key, cert in unprocessed:
        for n in cert_names(cert):
            if normalize(n) not in owners:
                errors.append(
                    f"certificate {key} sets process_domain_validation_options: false, but no processed DNS "
                    f"certificate of an acm instance in its dependencies.components (same account) carries "
                    f"{n} or its *./base twin, so nothing writes its validation record"
                )
    return errors


def zoned_names(module: str, variables: dict) -> list[tuple[str, str]]:
    """(what, name) pairs this instance writes into its zone_id."""
    if module == "acm":
        names = []
        for key, cert in sorted(dicts(variables.get("dns_domains")).items()):
            if not is_dns(cert) or not processes(cert):
                continue
            for name in [cert.get("domain_name")] + list(cert.get("subject_alternative_names") or []):
                if isinstance(name, str):
                    names.append((f"certificate {key}", name))
        return names
    if module == "apigateway" and isinstance(variables.get("domain_name"), str):
        return [("domain_name", variables["domain_name"])]
    return []


def certificate_problem(stacks: dict, stack_name: str, variables: dict) -> tuple[Optional[str], Optional[str]]:
    """(why an apigateway's certificate_arn does not cover its domain_name, or None; a warning, or None)."""
    domain = variables.get("domain_name")
    if not isinstance(domain, str):
        return None, None
    arn = variables.get("certificate_arn")
    ref = state_reference(stacks, stack_name, arn, "certificate_arns", "acm")
    if ref is None:
        if isinstance(arn, str) and arn.strip():
            return None, f"certificate_arn {arn!r} is a literal certificate ARN; domain_name {domain} is not checked against it"
        return None, None
    if isinstance(ref, str):
        return f"certificate_arn {ref}", None
    return certificate_error(ref, domain), None


def certificate_error(ref: tuple, domain: str) -> Optional[str]:
    """Why the acm certificate ref reads does not cover domain, or None."""
    component, target, key = ref
    cert = dicts((target.get("vars") or {}).get("dns_domains")).get(key)
    if cert is None:
        return f"certificate_arn reads {component} .certificate_arns.{key}, but {component} has no certificate {key!r}"
    names = [n for n in [cert.get("domain_name")] + list(cert.get("subject_alternative_names") or []) if isinstance(n, str)]
    if not any(covers(n, domain) for n in names):
        return f"certificate {component} {key} ({', '.join(names)}) does not cover domain_name {domain}"
    return None


def duplicate_errors(stacks: dict) -> list[str]:
    """A public zone name held twice in one stack, or an aws-dns-delegated zone by two real stacks.

    Two authoritative zones for one name answer differently, and two aws-dns-delegated
    instances overwrite each other's NS record in the parent (root_ns allow_overwrite).
    """
    errors, delegated = [], {}
    for stack_name, stack in sorted(stacks.items()):
        instances = stack.get("components", {}).get("terraform", {})
        held: dict = {}
        for zone in public_zones(instances):
            held.setdefault(normalize(zone.name), []).append(zone.label)
            stage = ((instances[zone.instance].get("settings") or {}).get("context") or {}).get("stage")
            if zone.config.get("kind") == DELEGATED and stage != check_dependencies.fixtures.FIXTURE_STAGE:
                delegated.setdefault(normalize(zone.name), set()).add(stack_name)
        errors += [f"{stack_name}: public zone {name} is held twice: {', '.join(labels)}" for name, labels in held.items() if len(labels) > 1]
    errors += [
        f"{min(owners)}: aws-dns-delegated zone {name} is held by stacks {', '.join(sorted(owners))}: their NS records overwrite each other"
        for name, owners in sorted(delegated.items()) if len(owners) > 1
    ]
    return errors


# Cloud Posse's account-map-less components (vendor.yaml *-mixins).
BYPASS_MODULES = (PRIMARY, DELEGATED, "aws-iam-role")
# The vars naming the Atmos auth identity a DNS consumer's second provider signs in as: aws-dns-delegated's
# aws.primary (Cloud Posse's providers-dns-primary mixin) and the house dns's aws.dns_account.
PROFILE_VARS = ("dns_primary_profile_name", "dns_account_profile_name")
RECORD_NAMES_KEY = "route53:ChangeResourceRecordSetsNormalizedRecordNames"


def signer_of(stacks: dict, stack_name: str, zone: Zone, instances: dict) -> Optional[str]:
    """The problem with how the stack's house dns signs and query-logs a vendored zone, or None."""
    want, found = normalize(zone.name), []
    for name, instance in sorted(instances.items()):
        if not check_dependencies.is_deployable(instance) or check_dependencies.module_name(name, instance) != "dns":
            continue
        variables = instance.get("vars") or {}
        for key, entry in sorted(dicts(variables.get("external_zones")).items()):
            target = entry.get("name")
            if target is None and entry.get("zone_id") is not None:
                resolved, _ = resolve_zone(stacks, stack_name, entry.get("zone_id"))
                target = (resolved or {}).get("name")
            if isinstance(target, str) and normalize(target) == want:
                found.append((name, key, entry, flag_on(variables.get("dnssec_enabled"))))
    if not found:
        return (f"{zone.instance} zone {zone.name} is not an external_zones entry of a dns instance of this stack: "
                "Cloud Posse ships it unsigned and unlogged, so the house dns must sign and query-log it")
    good = [f for f in found if f[3] and flag_on(f[2].get("dnssec_enabled")) and flag_on(f[2].get("enable_query_logging"))]
    if good:
        return None
    name, key = found[0][0], found[0][1]
    return (f"{zone.instance} zone {zone.name}: {name} external_zones.{key} must set dnssec_enabled and "
            "enable_query_logging (and the instance dnssec_enabled)")


def role_arn(instance: dict) -> Optional[str]:
    """The ARN of the IAM role an aws-iam-role instance creates (null-label id, use_fullname), or None."""
    variables = instance.get("vars") or {}
    account_id = ((instance.get("settings") or {}).get("environment") or {}).get("account_id")
    if not account_id or not ci_apply_role_arn.uses_fullname(instance):
        return None
    name = ci_apply_role_arn.role_name(instance)
    return f"arn:aws:iam::{account_id}:role{variables.get('path') or '/'}{name}" if name else None


WRITE_ACTION = "route53:ChangeResourceRecordSets"
RECORD_TYPES_KEY = "route53:ChangeResourceRecordSetsRecordTypes"
# The condition operators that restrict a name to the listed values (StringNotEquals and the like widen it).
NAME_OPERATORS = ("StringEquals", "ForAllValues:StringEquals")
ANY_NAME = "*"


def as_list(value) -> list:
    """A policy value (a string or a list of them) as a list."""
    return [value] if isinstance(value, str) else [v for v in value or [] if isinstance(v, str)] if isinstance(value, list) else []


# The IAM policy elements, exactly: aws_iam_policy_document (override_policy_documents, iam-role 0.23.0's
# path for policy_documents) decodes JSON keys case-insensitively, last match winning, so a
# "statement"/"effect" key or a case-only duplicate means something else to Terraform than to json.loads.
IAM_ELEMENTS = {"Version", "Id", "Statement", "Sid", "Effect", "Action", "NotAction", "Resource", "NotResource",
                "Principal", "NotPrincipal", "Condition"}


def unique_keys(pairs: list) -> dict:
    """json.loads object_pairs_hook: an object with a duplicate key, by case too, is invalid."""
    folded = [key.casefold() for key, _ in pairs]
    if len(set(folded)) != len(folded):
        raise ValueError(f"duplicate keys (case-insensitive) in {sorted(key for key, _ in pairs)}")
    return dict(pairs)


def document_statements(document) -> tuple[list[dict], Optional[str]]:
    """A policy_documents entry's statements, or the reason it is not a strict IAM JSON document."""
    try:
        parsed = json.loads(document, object_pairs_hook=unique_keys) if isinstance(document, str) else None
    except ValueError as error:
        return [], f"is not valid JSON with unique keys ({error})"
    found = parsed.get("Statement") if isinstance(parsed, dict) else None
    found = [found] if isinstance(found, dict) else found if isinstance(found, list) else []
    bad = sorted({key for element in [parsed, *found] if isinstance(element, dict) for key in element if key not in IAM_ELEMENTS})
    if bad:
        return [], f"has keys {bad} that are not IAM elements (Terraform reads keys in any case)"
    if not found or not all(isinstance(s, dict) for s in found):
        return [], "has no Statement object or list of objects"
    return found, None


def policy_statements(instance: dict) -> list[dict]:
    """An aws-iam-role instance's policy statements in IAM JSON form.

    From policy_statements (aws-iam-role's YAML form) and policy_documents (JSON strings); a
    document that is not strict IAM JSON (document_statements) has none here and fails DNS roles.
    """
    variables = instance.get("vars") or {}
    statements = [
        {"Effect": s.get("effect"), "Action": s.get("actions"), "NotAction": s.get("not_actions"),
         "Condition": s.get("condition")}
        for s in dicts(variables.get("policy_statements")).values()
    ]
    for document in variables.get("policy_documents") or []:
        statements += document_statements(document)[0]
    return statements


def grants_write(statement: dict) -> bool:
    """Whether an IAM statement allows route53:ChangeResourceRecordSets for NS records."""
    if str(statement.get("Effect", "")).lower() != "allow":
        return False
    action = WRITE_ACTION.lower()
    if statement.get("NotAction") is not None:
        if any(fnmatch.fnmatchcase(action, a.lower()) for a in as_list(statement.get("NotAction"))):
            return False
    elif not any(fnmatch.fnmatchcase(action, a.lower()) for a in as_list(statement.get("Action"))):
        return False
    condition = statement.get("Condition") if isinstance(statement.get("Condition"), dict) else {}
    for operator in NAME_OPERATORS:
        types = (condition.get(operator) or {}).get(RECORD_TYPES_KEY) if isinstance(condition.get(operator), dict) else None
        if types is not None and "NS" not in {t.upper() for t in as_list(types)}:
            return False
    return True


def record_names(instance: dict) -> set:
    """Every route53 record name an aws-iam-role instance's policy lets it write NS records for.

    Only Allow statements whose actions cover route53:ChangeResourceRecordSets (and whose
    RecordTypes condition, if any, includes NS) count, and only their StringEquals /
    ForAllValues:StringEquals record-name values: a Deny naming a zone allows nothing, and a
    StringNotEquals naming one is no restriction. A granting statement with no StringEquals record-name
    condition allows every name (ANY_NAME).
    """
    names = set()
    for statement in policy_statements(instance):
        if not grants_write(statement):
            continue
        condition = statement.get("Condition") if isinstance(statement.get("Condition"), dict) else {}
        listed = [(condition.get(op) or {}).get(RECORD_NAMES_KEY) for op in NAME_OPERATORS
                  if isinstance(condition.get(op), dict) and RECORD_NAMES_KEY in condition.get(op)]
        if not listed:
            return {ANY_NAME}
        # Several restricting operators in one statement all apply: their intersection.
        allowed = set.intersection(*({normalize(v) for v in as_list(values)} for values in listed))
        names |= allowed
    return names


def trust_errors(role: dict, account_id: Optional[str]) -> list[str]:
    """Principals of a DNS role (plan or apply) outside the one account that may assume it."""
    if not account_id:
        return ["its account id is unknown, so the role's trust cannot be checked"]
    principals = (role.get("vars") or {}).get("principals") or {}
    outside = sorted(
        f"{kind} {arn}" for kind, arns in principals.items() for arn in as_list(arns)
        if kind != "AWS" or not re.fullmatch(rf"arn:aws:iam::{re.escape(str(account_id))}:\S+", arn)
    )
    return [f"trusts {', '.join(outside)}, outside account {account_id}"] if outside else []


# aws-iam-role inputs that would widen a DNS role (plan or apply) past its policy and principals (main.tf,
# github-assume-role-policy.tf, eks-assume-role-policy.tf): any of them set is a failure.
WIDENING_INPUTS = {
    "managed_policy_arns": "attaches managed policies (any of them may write every record name)",
    "assume_role_policy": "sets a raw assume_role_policy (it replaces principals and assume_role_conditions)",
    "github_oidc_provider_enabled": "trusts GitHub OIDC",
    "eks_oidc_provider_enabled": "trusts an EKS OIDC provider",
    # aws-scp's DenyProtectedRoleTampering protects policy/<tenant>-*-dns-{plan,apply}-*, the role's id that
    # cloudposse/iam-role 0.23.0 names the policy by (dns_role_arn already pins the path to /).
    "policy_name": "sets policy_name, naming its policy outside aws-scp's protected policy/ patterns",
}
PRINCIPAL_ARN = "aws:principalarn"
# The condition operators that limit aws:PrincipalArn to the listed values.
PRINCIPAL_OPERATORS = {"arnlike", "arnequals", "stringequals", "stringlike"}
# Per DNS role kind: the other kind's CI role it never trusts, and who may in an error.
FORBIDDEN_ROLE = {"apply": "ci-plan", "plan": "ci-apply"}
TRUSTED_WHO = {"apply": "<tenant>-*-ci-apply roles and OrganizationAccountAccessRole may (never the CI plan roles)",
               "plan": "<tenant>-*-ci-plan roles may (never ci-apply or OrganizationAccountAccessRole)"}


def principal_arn_error(value, account_id: str, kind: str = "apply", tenant=None) -> bool:
    """Whether an aws:PrincipalArn value is anything but a CI role of this kind and tenant in the one trusted account
    (or, for apply, its OrganizationAccountAccessRole)."""
    if not isinstance(value, str) or FORBIDDEN_ROLE[kind] in value.lower():
        return True
    prefix = f"arn:aws:iam::{account_id}:role/"
    if kind == "apply" and value == f"{prefix}OrganizationAccountAccessRole":
        return False
    return not (tenant and value.startswith(f"{prefix}{tenant}-") and value.endswith(f"-ci-{kind}"))


def widening_errors(role: dict, account_id: Optional[str], kind: str = "apply") -> list[str]:
    """A DNS role's trust or permissions beyond principals, policy_statements and policy_documents.

    The owner rules (2026-10-31, E4f OQ-F2): the per-stage write roles never trust the CI plan roles and
    the read roles trust only them, so assume_role_conditions must limit aws:PrincipalArn to the stage
    account's roles of the kind and the role's tenant (an empty list trusts every principal of the account).
    """
    variables = role.get("vars") or {}
    tenant = ((role.get("settings") or {}).get("context") or {}).get("tenant")
    errors = [text for key, text in WIDENING_INPUTS.items()
              if (flag_on(variables.get(key)) if key.endswith("_enabled") else
                  bool(variables.get(key)) if key in ("managed_policy_arns", "policy_name") else
                  variables.get(key) is not None)]
    if not account_id:
        return errors
    conditions = [c for c in variables.get("assume_role_conditions") or []
                  if isinstance(c, dict) and str(c.get("variable", "")).lower() == PRINCIPAL_ARN]
    # A StringNotLike and the like narrows the trust further, so only the limiting operators' values count.
    limited = [c for c in conditions if str(c.get("test", "")).lower() in PRINCIPAL_OPERATORS]
    bad = sorted({str(v) for c in limited for v in c.get("values") or [None] if principal_arn_error(v, account_id, kind, tenant)})
    if bad:
        errors.append(f"lets aws:PrincipalArn {', '.join(bad)} assume it: only {account_id}'s {TRUSTED_WHO[kind]}")
    elif not limited:
        errors.append("has no assume_role_conditions ArnLike/ArnEquals/StringEquals/StringLike aws:PrincipalArn limit: "
                      f"every principal of {account_id} could assume it, the CI {FORBIDDEN_ROLE[kind][3:]} roles included")
    return errors


READ_ACTION_PREFIXES = ("route53:get", "route53:list")


def write_actions(role: dict) -> list[str]:
    """What a DNS plan role's Allow statements grant beyond Route 53 Get*/List* (a NotAction allows the rest)."""
    found = set()
    for statement in policy_statements(role):
        if str(statement.get("Effect", "")).lower() != "allow":
            continue
        if statement.get("NotAction") is not None:
            found.add("NotAction")
        found |= {a for a in as_list(statement.get("Action")) if not a.lower().startswith(READ_ACTION_PREFIXES)}
    return sorted(found)


def stage_role(stacks: dict, consumer: dict, kind: str) -> tuple[str, Optional[dict], Optional[str], Optional[str]]:
    """A DNS consumer's aws-iam-role/dns-<kind>-<settings.context.stage> in its settings.dns.stack: (where, the
    instance, and the dns_arn ci-apply-role-arn.py derives for it; or where, None, None and the derive's reason)."""
    stack, name = ci_apply_role_arn.dns_role_ref(consumer, kind)
    terraform = (stacks.get(stack) or {}).get("components", {}).get("terraform", {}) if isinstance(stack, str) else {}
    role = terraform.get(name)
    try:
        return f"{name} in settings.dns.stack {stack!r}", role, ci_apply_role_arn.dns_role_arn(role), None
    except ValueError as error:
        return f"{name} in settings.dns.stack {stack!r}", None, None, str(error)


# A DNS role's name (ci-plan may assume any <network account>:role/*-dns-plan-<stage>, catalog/aws-iam-role/ci):
# IAM role names are case-insensitive, so any case counts.
DNS_ROLE = re.compile(r"(?:^|[-/])dns-(plan|apply)-", re.IGNORECASE)
DNS_INSTANCE = re.compile(r"aws-iam-role/dns-(plan|apply)-(.+)")


def delegated_stages(stacks: dict) -> set:
    """The stages that delegate a zone: settings.context.stage of every non-abstract aws-dns-delegated."""
    return {((i.get("settings") or {}).get("context") or {}).get("stage")
            for s in stacks.values() for n, i in s.get("components", {}).get("terraform", {}).items()
            if (i.get("metadata") or {}).get("type") != "abstract" and check_dependencies.module_name(n, i) == DELEGATED}


def stage_account(role: dict, stages: set) -> tuple[Optional[str], Optional[str]]:
    """(settings.dns.delegated_stage, its account ID) when that stage delegates a zone from a workload account."""
    settings = role.get("settings") or {}
    stage = (settings.get("dns") or {}).get("delegated_stage")
    accounts = (settings.get("account_map") or {}).get("full_account_map") or {}
    if stage not in stages or stage not in accounts or stage in first_deploy_inputs.CORE_ACCOUNTS:
        return stage, None
    return stage, str(accounts[stage])


def condition_values(statement: dict, key: str) -> Optional[set]:
    """Every StringEquals / ForAllValues:StringEquals value of a condition key, or None when none limits it."""
    condition = statement.get("Condition") if isinstance(statement.get("Condition"), dict) else {}
    found = [condition[op][key] for op in NAME_OPERATORS if isinstance(condition.get(op), dict) and key in condition[op]]
    return {v for values in found for v in as_list(values)} if found else None


def apply_policy_problems(role: dict, record: str) -> list[str]:
    """What a DNS apply role's Allow statements grant beyond Route 53 Get*/List* and a NS/DS write of record only."""
    found = []
    for statement in policy_statements(role):
        if str(statement.get("Effect", "")).lower() != "allow":
            continue
        if statement.get("NotAction") is not None:
            found.append("NotAction")
        actions = as_list(statement.get("Action"))
        found += [a for a in actions if not a.lower().startswith(READ_ACTION_PREFIXES) and a.lower() != WRITE_ACTION.lower()]
        if WRITE_ACTION.lower() not in {a.lower() for a in actions}:
            continue
        names, types = condition_values(statement, RECORD_NAMES_KEY), condition_values(statement, RECORD_TYPES_KEY)
        if names is None or {normalize(n) for n in names} != {record}:
            found.append(f"{WRITE_ACTION} of names {sorted(names or [ANY_NAME])}")
        if not types or not {t.upper() for t in types} <= {"NS", "DS"}:
            found.append(f"{WRITE_ACTION} of types {sorted(types or [ANY_NAME])}")
    return found


def dns_role_errors(stacks: dict) -> list[str]:
    """Every DNS role, found by instance name or by role name, checked on its own (enabled before its consumers).

    A non-abstract aws-iam-role/dns-* instance, or a deployable aws-iam-role whose role is named *-dns-<kind>-*,
    must be aws-iam-role/dns-<kind>-<stage> named *dns-<kind>-<stage>, with settings.dns.delegated_stage a delegated
    stage's workload account, and its trust and policy are those of its kind for that account: plan reads Route 53
    only and trusts <tenant>-*-ci-plan; apply reads Route 53 and writes only <stage>.<apex> NS/DS, and trusts
    <tenant>-*-ci-apply and OrganizationAccountAccessRole.
    """
    errors, stages = [], delegated_stages(stacks)
    for stack_name, stack in sorted(stacks.items()):
        for key, role in sorted(stack.get("components", {}).get("terraform", {}).items()):
            if (role.get("metadata") or {}).get("type") == "abstract" or check_dependencies.module_name(key, role) != "aws-iam-role":
                continue
            deployable = check_dependencies.is_deployable(role)
            name = ci_apply_role_arn.role_name(role) if deployable else ""
            if not (DNS_ROLE.search(name) or key.casefold().startswith("aws-iam-role/dns-")):
                continue
            (stage, account_id), where, instance = stage_account(role, stages), f"{stack_name}: {key}", DNS_INSTANCE.fullmatch(key)
            if account_id is None:
                errors.append(f"{where}: settings.dns.delegated_stage {stage!r} is not the stage of an aws-dns-delegated "
                              "instance with a workload account in settings.account_map.full_account_map")
                continue
            if not instance or instance.group(2) != stage:
                errors.append(f"{where}: a DNS role must be the instance aws-iam-role/dns-<plan|apply>-<stage> of its "
                              "kind and settings.dns.delegated_stage (catalog/aws-iam-role/dns-delegation)")
                continue
            kind = instance.group(1)
            if not deployable:
                continue
            if not re.fullmatch(rf"(?:.*[-/])?dns-{kind}-{re.escape(stage)}", name, re.IGNORECASE):
                errors.append(f"{where}: its role name {name!r} must end with dns-{kind}-{stage}, its kind and stage")
                continue
            problems = trust_errors(role, account_id) + widening_errors(role, account_id, kind)
            problems += [f"policy_documents[{i}] {p}" for i, d in enumerate((role.get("vars") or {}).get("policy_documents") or [])
                         for p in [document_statements(d)[1]] if p]
            if kind == "plan" and write_actions(role):
                problems.append(f"allows {', '.join(write_actions(role))}: a plan role reads Route 53 only (Get*/List*)")
            domain = ((role.get("settings") or {}).get("environment") or {}).get("domain_name")
            record = normalize(f"{stage}.{domain}")
            extra = apply_policy_problems(role, record) if kind == "apply" else []
            if extra:
                problems.append(f"allows {'; '.join(extra)}: an apply role reads Route 53 (Get*/List*) and writes only "
                                f"{record} NS/DS")
            errors += [f"{where}: the {kind} role {role_arn(role) or key} {p}" for p in problems]
    return errors


def private_zone_errors(stacks: dict) -> list[str]:
    """A private zone in a settings.dns.stack: its DNS roles read every zone of the account (ReadZones on *)."""
    dns_stacks = {((i.get("settings") or {}).get("dns") or {}).get("stack")
                  for s in stacks.values() for i in s.get("components", {}).get("terraform", {}).values()}
    errors = []
    for stack_name in sorted(n for n in dns_stacks if n in stacks):
        for name, instance in sorted(stacks[stack_name].get("components", {}).get("terraform", {}).items()):
            if not check_dependencies.is_deployable(instance):
                continue
            house = dicts((instance.get("vars") or {}).get("zones")) if check_dependencies.module_name(name, instance) == "dns" else {}
            private = [z.get("name") for z in house.values() if not is_public(z)]
            private += [z.name for z in cp_zones(name, instance, private=True) if not is_public(z.config)]
            errors += [f"{stack_name}: {name}: zone {z} is private, in settings.dns.stack: the DNS plan roles read every "
                       "zone of this account (ReadZones on *), so a pull request plan could read it" for z in private]
    return errors


def profile_errors(module: str, instance: dict) -> list[str]:
    """A profile var (PROFILE_VARS) that is not settings.dns.profile, and for a deployable aws-dns-delegated, its
    dns_primary_profile_name unset or not required: the mixin's default (core-dns/terraform) is no identity here."""
    profile = ((instance.get("settings") or {}).get("dns") or {}).get("profile")
    variables, errors = instance.get("vars") or {}, []
    wanted = [k for k in PROFILE_VARS if variables.get(k) is not None]
    if module == DELEGATED and check_dependencies.is_deployable(instance) and "dns_primary_profile_name" not in wanted:
        wanted.append("dns_primary_profile_name")
    if not wanted:
        return []
    if not isinstance(profile, str) or not profile:
        return [f"settings.dns.profile is {profile!r}: set the DNS identity's name (stacks/orgs/fnx/_defaults.yaml)"]
    errors += [f"{key} {variables.get(key)!r} is not settings.dns.profile {profile!r}: the second provider must sign in "
               "as the DNS identity CI chains into the derived dns_arn" for key in wanted if variables.get(key) != profile]
    identity = ((instance.get("auth") or {}).get("identities") or {}).get(profile)
    required = flag_on((identity or {}).get("required"), f"auth.identities.{profile}.required")
    if module == DELEGATED and check_dependencies.is_deployable(instance) and not required:
        errors.append(f"auth.identities.{profile}.required is not true: Atmos would not sign in as {profile}, so "
                      "aws.primary would find no profile (catalog/aws-dns-delegated/main.yaml)")
    return errors


def vendored_dns_errors(stacks: dict) -> list[str]:
    """Unsigned or unlogged vendored zones, account-map lookups, a wrong aws.primary role, and the DNS roles."""
    errors, stages = [], delegated_stages(stacks)
    for stack_name, stack in sorted(stacks.items()):
        instances = stack.get("components", {}).get("terraform", {})
        for name, instance in sorted(instances.items()):
            module = check_dependencies.module_name(name, instance)
            variables, where = instance.get("vars") or {}, f"{stack_name}: {name}"
            if (instance.get("metadata") or {}).get("type") != "abstract":
                errors += [f"{where}: {p}" for p in profile_errors(module, instance)]
            # Every other consumer (a house dns's aws.dns_account, a required DNS identity): both kinds must derive.
            if module != DELEGATED and ci_apply_role_arn.is_dns_consumer(module, instance):
                for kind in ci_apply_role_arn.KINDS:
                    label, _, _, problem = stage_role(stacks, instance, kind)
                    errors += [f"{where}: {label} {problem}: the CI derive has no {kind} dns_arn for it"] if problem else []
            # ci-plan cannot plan the ARN path (the apply role trusts only *-ci-apply); the DNS identity's profile can.
            if module == "dns" and check_dependencies.is_deployable(instance) and variables.get("dns_account_assume_role_arn"):
                errors.append(f"{where}: dns_account_assume_role_arn is set on an enabled dns: CI plans would assume the "
                              "apply role, which trusts only *-ci-apply; set dns_account_profile_name to settings.dns.profile "
                              "and auth.identities.<settings.dns.profile>.required instead")
            if not check_dependencies.is_deployable(instance) or module not in BYPASS_MODULES:
                continue
            if flag_on(variables.get("account_map_enabled", True)):
                errors.append(f"{where}: account_map_enabled must be false (no account-map: Cloud Posse Evolution 4; "
                              "inherit the abstract account-map-bypass)")
                continue
            zones = cp_zones(name, instance)
            errors += [f"{where}: {p}" for p in (signer_of(stacks, stack_name, z, instances) for z in zones) if p]
            if module != DELEGATED:
                continue
            label, plan, _, problem = stage_role(stacks, instance, "plan")
            errors += [] if plan else [f"{where}: {label} {problem}: this stage's CI plans could not read the apex zone"]
            # aws.primary's apply role is exactly this stage's, the derive's apply dns_arn (ci-apply-role-arn.py), the
            # one source of its ARN (profile_errors ties the profile to it), so dns_role_errors holds its trust and policy.
            label, role, arn, problem = stage_role(stacks, instance, "apply")
            if role is None:
                errors.append(f"{where}: {label} {problem}: aws.primary ({DELEGATED}'s dns_primary_profile_name) has "
                              "no apply role to sign in to")
                continue
            allowed = record_names(role)
            errors += [f"{where}: zone {z.name}: the delegation role {arn} does not allow it in {RECORD_NAMES_KEY}"
                       for z in zones if normalize(z.name) not in allowed and ANY_NAME not in allowed]
            account_id = ((instance.get("settings") or {}).get("environment") or {}).get("account_id")
            if stage_account(role, stages)[1] != account_id or not account_id:
                errors.append(f"{where}: the delegation role {arn} is not this stage account's ({account_id}): "
                              f"its settings.dns.delegated_stage is {stage_account(role, stages)[0]!r}")
    return errors + dns_role_errors(stacks) + private_zone_errors(stacks)


def query_log_suffix(variables: dict) -> Optional[str]:
    """The dns query-logging policy suffix (query-logging.tf query_log_name_suffix), or None if it logs nothing."""
    logged = [
        normalize(z["name"]) for z in dicts(variables.get("zones")).values()
        if isinstance(z.get("name"), str) and flag_on(z.get("enable_query_logging")) and is_public(z)
    ] + [
        normalize(z["name"]) for z in dicts(variables.get("external_zones")).values()
        if isinstance(z.get("name"), str) and flag_on(z.get("enable_query_logging"))
    ]
    if not logged and not any(flag_on(z.get("enable_query_logging")) for z in dicts(variables.get("external_zones")).values()):
        return None
    pinned = variables.get("query_logging_name")
    return str(pinned) if pinned else (sorted(logged)[0].replace(".", "-") if logged else None)


def log_policy_name_errors(stacks: dict) -> list[str]:
    """Two dns instances of one account whose query-logging policy and key alias names collide."""
    held, accounts = {}, account_names(stacks)
    for stack_name, stack in sorted(stacks.items()):
        for name, instance in sorted(stack.get("components", {}).get("terraform", {}).items()):
            stage = ((instance.get("settings") or {}).get("context") or {}).get("stage")
            if (not check_dependencies.is_deployable(instance) or stage == check_dependencies.fixtures.FIXTURE_STAGE
                    or check_dependencies.module_name(name, instance) != "dns"):
                continue
            variables = instance.get("vars") or {}
            suffix = query_log_suffix(variables)
            if suffix is None:
                continue
            for (account, _) in log_policies(stack_name, name, instance, accounts, stacks)[0]:
                held.setdefault((account, suffix), set()).add(f"{stack_name} {name}")
    return [
        f"account {account}: route53-query-logging-{suffix} (policy and key alias) is created by {', '.join(sorted(owners))}: "
        "set a distinct query_logging_name"
        for (account, suffix), owners in sorted(held.items()) if len(owners) > 1
    ]


# CloudWatch Logs account-scoped resource policies per region and account (a hard quota).
LOG_POLICY_LIMIT = 10
QUERY_LOG_REGION = "us-east-1"  # Route 53 only publishes query logs there (dns query-logging.tf)


def default_on(variables: dict, key: str) -> bool:
    """A bool variable whose Terraform default is true: unset counts as on."""
    return variables.get(key) is None or flag_on(variables[key])


def account_names(stacks: dict) -> dict:
    """Account id -> the account names it stands for (settings.account_map and settings.environment)."""
    names: dict = {}
    for stack in stacks.values():
        for instance in stack.get("components", {}).get("terraform", {}).values():
            settings = instance.get("settings") or {}
            pairs = dict((settings.get("account_map") or {}).get("full_account_map") or {})
            env = settings.get("environment") or {}
            if env.get("account") and env.get("account_id"):
                pairs[env["account"]] = env["account_id"]
            for account, account_id in pairs.items():
                names.setdefault(str(account_id), set()).add(str(account))
    return names


def dns_accounts(role: str, account: str, accounts: dict) -> tuple[list[str], list[str]]:
    """(account names the dns module's aws.dns_account provider lands in, problems).

    With no role the provider uses this instance's own credentials, so its own account. An id
    several names share (the placeholder account map) counts in each, which never undercounts;
    an id no stack names cannot be counted, so it is a problem.
    """
    if not role:
        return [account], []
    parts = role.split(":")
    account_id = parts[4] if len(parts) >= 6 else ""
    names = sorted(accounts.get(account_id, ()))
    if names:
        return names, []
    return [], [
        f"dns_account_assume_role_arn {role!r} names account id {account_id or '(none)'}, which no stack's "
        "settings.account_map.full_account_map or settings.environment.account_id holds, so its CloudWatch "
        "Logs resource policy cannot be counted against an account"
    ]


def stack_account(stacks: dict, stack) -> Optional[str]:
    """The one account (settings.environment.account) a stack's instances deploy to, or None."""
    terraform = (((stacks.get(stack) or {}).get("components") or {}).get("terraform") or {}) if isinstance(stack, str) else {}
    found = {((i.get("settings") or {}).get("environment") or {}).get("account") for i in terraform.values() if isinstance(i, dict)}
    found.discard(None)
    return str(next(iter(found))) if len(found) == 1 else None


def log_policies(
    stack_name: str, name: str, instance: dict, accounts: dict, stacks: Optional[dict] = None
) -> tuple[list[tuple[str, str]], list[str]]:
    """((account, region) of each account-scoped CloudWatch Logs resource policy an instance creates, problems).

    accounts is account_names(stacks); stacks finds settings.dns.stack's account for dns_account_profile_name.
    """
    module, variables = check_dependencies.module_name(name, instance), instance.get("vars") or {}
    account = str(((instance.get("settings") or {}).get("environment") or {}).get("account") or stack_name)
    if module == "waf":
        # waf main.tf: manage_log_resource_policy = enabled && enable_logging && manage_log_resource_policy
        logs = all(default_on(variables, key) for key in ("enabled", "enable_logging", "manage_log_resource_policy"))
        region = QUERY_LOG_REGION if str(variables.get("scope", "")).upper() == "CLOUDFRONT" else str(variables.get("region"))
        return ([(account, region)] if logs else []), []
    if module != "dns":
        return [], []
    # Public zones the dns module moves to aws.dns_account (multi_account_dns_delegation), and
    # external_zones with dns_account: their policy is in the DNS account.
    moved = flag_on(variables.get("multi_account_dns_delegation"))
    places = {
        moved for zone in dicts(variables.get("zones")).values()
        if flag_on(zone.get("enable_query_logging")) and is_public(zone)
    } | {
        bool(zone.get("dns_account")) for zone in dicts(variables.get("external_zones")).values()
        if flag_on(zone.get("enable_query_logging"))
    }
    found = [(account, QUERY_LOG_REGION)] if False in places else []
    if True not in places:
        return found, []
    role = str(variables.get("dns_account_assume_role_arn") or "")
    if not role and variables.get("dns_account_profile_name"):
        # The profile is the DNS identity, which CI chains into a role in settings.dns.stack's (network) account.
        dns_stack = ((instance.get("settings") or {}).get("dns") or {}).get("stack")
        remote = stack_account(stacks or {}, dns_stack)
        if not remote:
            return found, [f"dns_account_profile_name is set but settings.dns.stack {dns_stack!r} has no single "
                           "settings.environment.account, so its DNS-account CloudWatch Logs resource policy "
                           "cannot be counted against an account"]
        return found + [(remote, QUERY_LOG_REGION)], []
    remote, problems = dns_accounts(role, account, accounts)
    # The DNS-account policy is its own resource even when that account is this one, so both count.
    return found + [(other, QUERY_LOG_REGION) for other in remote], problems


def log_policy_errors(stacks: dict) -> list[str]:
    """Accounts and regions whose house-created CloudWatch Logs resource policies exceed the quota."""
    held: dict = {}
    errors, accounts = [], account_names(stacks)
    for stack_name, stack in sorted(stacks.items()):
        for name, instance in sorted(stack.get("components", {}).get("terraform", {}).items()):
            stage = ((instance.get("settings") or {}).get("context") or {}).get("stage")
            if not check_dependencies.is_deployable(instance) or stage == check_dependencies.fixtures.FIXTURE_STAGE:
                continue
            places, problems = log_policies(stack_name, name, instance, accounts, stacks)
            errors += [f"{stack_name}: {name}: {problem}" for problem in problems]
            for place in places:
                held.setdefault(place, []).append(f"{stack_name} {name}")
    return errors + [
        f"account {account} region {region}: {len(owners)} CloudWatch Logs resource policies "
        f"(quota {LOG_POLICY_LIMIT} per region and account): {', '.join(owners)}"
        for (account, region), owners in sorted(held.items()) if len(owners) > LOG_POLICY_LIMIT
    ]


def check(stacks: dict) -> tuple[list[str], list[str]]:
    """(errors, warnings)."""
    errors, warnings = [], []
    everywhere = {
        normalize(z.name) for stack in stacks.values() for z in public_zones(stack.get("components", {}).get("terraform", {}))
    }
    errors += duplicate_errors(stacks) + log_policy_errors(stacks)
    for stack_name, stack in sorted(stacks.items()):
        instances = stack.get("components", {}).get("terraform", {})
        zones = public_zones(instances)
        errors += delegation_errors(stacks, stack_name, zones, everywhere)
        for name, instance in sorted(instances.items()):
            if not check_dependencies.is_deployable(instance):
                continue
            module = check_dependencies.module_name(name, instance)
            variables = instance.get("vars") or {}
            where = f"{stack_name}: {name}"
            if module == "dns":
                found, warned = dns_errors(stacks, stack_name, where, variables, zones, everywhere)
                errors, warnings = errors + found, warnings + warned
                continue
            if module == "apigateway":
                problem, warning = certificate_problem(stacks, stack_name, variables)
                if problem:
                    errors.append(f"{where}: {problem}")
                if warning:
                    warnings.append(f"{where}: {warning}")
            if module == "acm":
                errors += [f"{where}: {e}" for e in borrowed_validation_errors(stacks, stack_name, instance)]
            names = zoned_names(module, variables)
            zone_id = variables.get("zone_id")
            if not names or zone_id in (None, ""):
                continue
            zone, problem = resolve_zone(stacks, stack_name, zone_id)
            if problem:
                errors.append(f"{where}: zone_id {problem}")
            elif zone is None:
                warnings.append(f"{where}: zone_id {zone_id!r} is a literal zone id; its names are not checked")
            else:
                for what, domain in names:
                    problem = placement_error(domain, zone, zones)
                    if problem:
                        errors.append(f"{where} {what}: {problem}")
    return errors, warnings


def main() -> int:
    stacks = json.load(sys.stdin)
    errors, warnings = ci_apply_role_arn.flag_errors(stacks), []
    if not errors:
        try:
            errors, warnings = check(stacks)
            # Separate from check() (placement and quota), so each part is tested on its own fixtures.
            errors += log_policy_name_errors(stacks) + vendored_dns_errors(stacks)
        except ValueError as error:  # a nested var (an external_zones entry) flag_errors does not scan
            errors = [f"{error}; Atmos/Terraform reads only true or false"]
    errors = check_dependencies.fixtures.fatal(errors, "check-domains")
    for warning in warnings:
        print(f"WARN {warning}")
    for error in errors:
        print(f"ERROR {error}")
    if errors:
        print(f"{len(errors)} domain problem(s)")
        return 1
    print(
        "every dns record, acm domain/SAN and apigateway custom domain is inside the zone it is written to, "
        "every public subzone is delegated from its parent zone, every apigateway certificate covers its domain, "
        "every acm certificate that writes no validation record depends on a same-account one that does, "
        f"no account and region holds more than {LOG_POLICY_LIMIT} house CloudWatch Logs resource policies "
        "(nor two of one name), and every vendored Cloud Posse zone is signed and query-logged by the house dns, "
        "with no account-map, aws.primary's delegation role allowing it alone, trusted by its account's apply roles alone, "
        "and its stage's plan role read-only, trusted by its account's plan roles alone"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
