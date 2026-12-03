#!/usr/bin/env python3
"""Fail any committed Atmos auth default: only a profile (profiles/<role>/atmos.yaml) may hold one.

Usage: check-auth-defaults.py --config <describe config JSON> --profile-config <JSON> --profile-config-unset <JSON> < <describe stacks JSON>
  --config: `atmos describe config --format json` (atmos.yaml as Atmos loads it);
  --profile-config: the same with the CI profile merged in, as the lint runs it:
            ATMOS_PROFILE=<ci profile> ATMOS_CI_ROLE_ARN=<--role-arn> atmos describe config --format json;
  --profile-config-unset: the same with ATMOS_CI_ROLE_ARN and ATMOS_CI_DNS_ROLE_ARN unset (env -u);
  --role-arn, --dns-role-arn: the two dummies (they must differ); default $ATMOS_CI_ROLE_ARN, $ATMOS_CI_DNS_ROLE_ARN
            (lint.yaml sets each once, workflow-level); every other role profile is described here;
  stdin:    `atmos describe stacks --process-functions=false --format json`, where each
            component's `auth` is atmos.yaml's deep-merged with its stack's own.
Both must be described with ATMOS_PROFILE unset (lint step stack-checks does): a profile is
the one place a human default belongs, since CI sets only ATMOS_PROFILE=github (no default;
the `ci` identity is selected by ATMOS_IDENTITY), and only --profile, ATMOS_PROFILE or atmos.yaml `profiles.default` loads one.

ERROR, each naming the file, the key and the fix:
  - atmos.yaml `profiles.default`: it loads that profile, and its default, in CI too;
  - in atmos.yaml or in a stack's `auth` section: an identity with `default: true` or
    `required: true`, or a provider with `default: true`. Any of them makes every
    non-interactive `atmos terraform plan`/`deploy`/`lint` (CI) try an SSO login and fail
    without a TTY, even with AWS env credentials (E4d0 spike, 2026-10-31).
    One exception (E4f0 D4): `auth.identities.<P>.required: true` on a DNS consumer (is_dns_consumer
    without that flag, as if enabled), P = settings.dns.profile (else dns-primary), one value. Both
    ways: `required` elsewhere fails, and so does an enabled consumer without it (all are disabled
    until E6b). Atmos templates no identity key (D5): a required dns-primary while P differs fails.
  - an `aws/iam-identity-center` provider whose `region` differs from the resolved
    `vars.region` of an aws-identity-center instance (its stack's region mixin is the single
    source; atmos.yaml repeats it as a literal because an `!include` there resolves against
    the working directory), or such a provider with no such instance.
  - the CI profile (what --profile-config adds to --config) is not a `github/oidc` provider with
    audience sts.amazonaws.com plus `aws/assume-role` identities via it, holds a default or
    required, edits atmos.yaml's own providers or identities, adds a key outside `auth`, or names the
    role by anything but `!env ATMOS_CI_ROLE_ARN` with no default. The last is read from the resolved
    values: the role must equal --role-arn when the env is set and be empty when it is unset, so a
    literal ARN, a literal hidden as the `!env` default, another env var or a missing one all fail
    (the raw profile text would need a YAML parser here).
    Its identity P (E4f0 D1) must be `aws/assume-role` chained `via.identity` from a provider identity
    (ci), its role from `!env ATMOS_CI_DNS_ROLE_ARN` the same way; no other identity may chain.
  - another role profile (each one `atmos profile list` finds in the repo: profiles.base_path, .atmos/profiles/,
    profiles/; a user xdg one that shares a repo name is an ERROR, it hides the repo copy) with a `required`; managers or devops
    (DNS_ROLES) without P as an `aws/permission-set` of DNS_PERMISSION_SETS in <tenant>-network, by account name,
    never id; any other role defining P; a profile Atmos cannot describe. An empty settings.dns.profile fails.
A stack-level finding is reported once per stack. Every component type is walked; abstract
instances are skipped. Exits 1 on any ERROR.
"""
import argparse
import importlib.util
import json
import os
import pathlib
import subprocess
import sys

# The DNS consumer rule and the DNS identity's default key have one copy: the CI derive's (E4f3).
_spec = importlib.util.spec_from_file_location("ci_apply_role_arn", pathlib.Path(__file__).with_name("ci-apply-role-arn.py"))
ci_apply_role_arn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci_apply_role_arn)

IDENTITY_CENTER_PROVIDER = "aws/iam-identity-center"
IDENTITY_CENTER_COMPONENT = "aws-identity-center"
CI_PROFILE = "profiles/<ci profile>/atmos.yaml"
CI_AUDIENCE = "sts.amazonaws.com"
FIX = "move it to profiles/<role>/atmos.yaml and select the role with ATMOS_PROFILE=<role>"
REQUIRED_FIX = "required is allowed only as auth.identities.<settings.dns.profile>.required on a DNS consumer (E4f0 D4)"
# The role profiles whose group holds AdministratorAccess in <tenant>-network (catalog/aws-identity-center): E4f0 D1.
DNS_ROLES = ("managers", "devops")
# What their dns-primary may name: the permission sets allowed, and the account, <tenant>-<this account map key>.
DNS_PERMISSION_SETS = ("DNSRecordAdministratorAccess",)  # upstream policy-DNSAdministratorAccess.tf's name (owner, E4f4c)
NETWORK_ACCOUNT_KEY = "network"


def on(value) -> bool:  # a flag Atmos acts on, read as the derive reads it; an unreadable one fails closed
    try:
        return ci_apply_role_arn.flag(value, "flag") is True
    except ValueError:
        return True


def dns_profile(instance: dict) -> str:
    """The DNS identity key a component's second provider names: settings.dns.profile, else dns-primary."""
    return (((instance or {}).get("settings") or {}).get("dns") or {}).get("profile") or ci_apply_role_arn.DNS_PROFILE


def is_consumer(name: str, instance: dict) -> bool:
    """is_dns_consumer by what the instance is, whatever its `required` and whether it is enabled yet."""
    metadata = instance.get("metadata") or {}
    module = instance.get("component") or metadata.get("component") or name
    return ci_apply_role_arn.is_dns_consumer(module, {**instance, "auth": None, "metadata": {**metadata, "enabled": True}})


def flagged(auth: dict) -> list[str]:
    """`auth.<...>.<flag>` keys set to true: the defaults (and required) Atmos would act on."""
    keys = []
    for provider, config in sorted(((auth or {}).get("providers") or {}).items()):
        if on((config or {}).get("default")):
            keys.append(f"auth.providers.{provider}.default")
    for identity, config in sorted(((auth or {}).get("identities") or {}).items()):
        for flag in ("default", "required"):
            if on((config or {}).get(flag)):
                keys.append(f"auth.identities.{identity}.{flag}")
    return keys


def check_config(config: dict) -> tuple[list[str], set[str]]:
    errors = []
    profile = ((config or {}).get("profiles") or {}).get("default")
    if profile:
        errors.append(
            f"atmos.yaml: profiles.default is {profile!r}, which loads that profile in CI too:"
            " remove it; a human selects a role with ATMOS_PROFILE=<role>"
        )
    keys = flagged((config or {}).get("auth"))
    if profile:
        # It may already sit in that profile: the profiles.default error above carries the fix.
        where = f"atmos.yaml or profiles/{profile}/atmos.yaml (loaded by profiles.default)"
        errors += [f"{where}: {key}: true" for key in keys]
    else:
        errors += [f"atmos.yaml: {key}: true: remove it; {FIX}" for key in keys]
    return errors, set(keys)


def check_stacks(stacks: dict, in_config: set[str]) -> list[str]:
    findings, errors = {}, []
    for stack_name, stack in sorted((stacks or {}).items()):
        for kind, instances in sorted(((stack or {}).get("components") or {}).items()):
            for name, instance in sorted((instances or {}).items()):
                instance = instance or {}
                if (instance.get("metadata") or {}).get("type") == "abstract":
                    continue
                profile, keys = dns_profile(instance), flagged(instance.get("auth"))
                consumer, required = kind == "terraform" and is_consumer(name, instance), f"auth.identities.{profile}.required"
                if consumer and ci_apply_role_arn.is_deployable(instance) and required not in keys:
                    errors.append(f"{stack_name}: {name} is an enabled DNS consumer without {required}: true: add it to its"
                                  " catalog entry, or Atmos never signs in to the identity its second provider's profile names")
                for key in keys:
                    if key in in_config or (consumer and key == required):
                        continue
                    found = findings.setdefault((stack_name, key), {"names": [], "files": set()})
                    found["names"].append(f"{kind}/{name}" if kind != "terraform" else name)
                    if instance.get("atmos_stack_file"):
                        found["files"].add(f"stacks/{instance['atmos_stack_file']}.yaml")
    return errors + [
        f"{stack_name}: {key}: true in the stack's auth section"
        f" ({', '.join(sorted(found['files'])) or 'its manifest'} or a file it imports;"
        f" {len(found['names'])} component(s), e.g. {found['names'][0]}): remove it;"
        f" {REQUIRED_FIX if key.endswith('.required') else FIX}"
        for (stack_name, key), found in sorted(findings.items())
    ]


def check_region(config: dict, stacks: dict) -> list[str]:
    """Each Identity Center provider's region is the aws-identity-center instance's vars.region."""
    providers = {
        name: (provider or {}).get("region")
        for name, provider in sorted((((config or {}).get("auth") or {}).get("providers") or {}).items())
        if (provider or {}).get("kind") == IDENTITY_CENTER_PROVIDER
    }
    if not providers:
        return []
    instances = []
    for stack_name, stack in sorted((stacks or {}).items()):
        for name, instance in sorted((((stack or {}).get("components") or {}).get("terraform") or {}).items()):
            metadata = (instance or {}).get("metadata") or {}
            if metadata.get("component") == IDENTITY_CENTER_COMPONENT and metadata.get("type") != "abstract":
                instances.append((stack_name, name, ((instance or {}).get("vars") or {}).get("region")))
    if not instances:
        return [
            f"atmos.yaml: auth.providers.{name}: no {IDENTITY_CENTER_COMPONENT} instance in any stack to take"
            " its region from: add the instance, or remove the provider"
            for name in providers
        ]
    return [
        f"atmos.yaml: auth.providers.{name}.region is {region!r}, but {IDENTITY_CENTER_COMPONENT} in {stack_name}"
        f" ({instance}) has vars.region {home!r}, Identity Center's home region (set by the region mixin"
        f" under stacks/mixins/region/ that {stack_name} imports, the single source): set"
        f" auth.providers.{name}.region: {home} in atmos.yaml"
        for name, region in providers.items()
        for stack_name, instance, home in instances
        if region != home
    ]


def check_profile(config: dict, profile_config: dict, unset_config: dict, role_arn: str,
                  dns_role_arn: str, profile: str = ci_apply_role_arn.DNS_PROFILE) -> list[str]:
    """What the CI profile adds to atmos.yaml's auth: an OIDC provider, generic identities and the DNS identity."""
    base = (config or {}).get("auth") or {}
    merged = (profile_config or {}).get("auth") or {}
    unset = (unset_config or {}).get("auth") or {}
    errors = [
        f"{CI_PROFILE}: adds `{key}` outside `auth`: remove it; the profile holds auth providers and identities only"
        for key in sorted(set(config or {}) | set(profile_config or {}))
        if key != "auth" and (config or {}).get(key) != (profile_config or {}).get(key)
    ]
    added = {}
    for kind in ("providers", "identities"):
        added[kind] = {}
        for name, entry in sorted((merged.get(kind) or {}).items()):
            if name not in (base.get(kind) or {}):
                added[kind][name] = entry
            elif entry != base[kind][name]:
                errors.append(
                    f"{CI_PROFILE}: auth.{kind}.{name} edits atmos.yaml's: don't change atmos.yaml's providers"
                    " or identities in the CI profile, add its own"
                )
    errors += [
        f"{CI_PROFILE}: {key}: true: remove it; "
        + (REQUIRED_FIX if key.endswith(".required") else "CI selects the identity with ATMOS_IDENTITY=ci")
        for key in flagged(added)
    ]
    dns = {name for name, identity in added["identities"].items()
           if name == profile.lower() or ((identity or {}).get("via") or {}).get("identity")}
    if profile.lower() not in added["identities"]:
        errors.append(f"{CI_PROFILE}: no auth.identities.{profile} (settings.dns.profile): add it, kind aws/assume-role"
                      " via.identity: ci, assume_role: !env ATMOS_CI_DNS_ROLE_ARN (E4f0 D1)")
    if not added["providers"] or not added["identities"]:
        errors.append(
            f"{CI_PROFILE}: adds no auth provider or no identity to atmos.yaml's: restore the OIDC provider"
            " (kind github/oidc) and the ci identity (kind aws/assume-role)"
        )
    for name, provider in added["providers"].items():
        kind = (provider or {}).get("kind")
        audience = ((provider or {}).get("spec") or {}).get("audience")
        if kind != "github/oidc" or audience != CI_AUDIENCE:
            errors.append(
                f"{CI_PROFILE}: auth.providers.{name} is kind {kind!r} with audience {audience!r}: set"
                f" kind: github/oidc and spec.audience: {CI_AUDIENCE} (the aud the CI roles trust)"
            )
    for name, identity in added["identities"].items():
        identity = identity or {}
        via = (identity.get("via") or {}).get("provider")
        chained = (identity.get("via") or {}).get("identity")
        env, expected = ("ATMOS_CI_DNS_ROLE_ARN", dns_role_arn) if name in dns else ("ATMOS_CI_ROLE_ARN", role_arn)
        if name in dns and (name != profile.lower() or identity.get("kind") != "aws/assume-role" or via
                            or chained not in set(added["identities"]) - dns):
            errors.append(f"{CI_PROFILE}: auth.identities.{name} is kind {identity.get('kind')!r} via {identity.get('via')!r}:"
                          f" the one chained identity is {profile} (settings.dns.profile): kind aws/assume-role and"
                          f" via.identity: a provider identity ({', '.join(sorted(set(added['identities']) - dns))})")
        elif name not in dns and (identity.get("kind") != "aws/assume-role" or via not in added["providers"]):
            errors.append(
                f"{CI_PROFILE}: auth.identities.{name} is kind {identity.get('kind')!r} via {via!r}: set"
                f" kind: aws/assume-role and via.provider: one of the profile's providers"
                f" ({', '.join(added['providers']) or 'none'})"
            )
        role = (identity.get("principal") or {}).get("assume_role")
        fallback = (((unset.get("identities") or {}).get(name) or {}).get("principal") or {}).get("assume_role")
        if role != expected or fallback:
            errors.append(
                f"{CI_PROFILE}: auth.identities.{name}.principal.assume_role resolved to {role!r} with"
                f" {env}={expected} and to {fallback!r} with it unset (it must be the first and"
                f" empty): write `assume_role: !env {env}` with no default and no literal ARN"
                " (CI derives it per job, ci-apply-role-arn.py)"
            )
    return errors


def check_role_profiles(config: dict, roles: dict, profile: str, accounts: set = frozenset({"fnx-network"}),
                        paths: dict = None) -> list[str]:
    """Each human role profile: no `required`; DNS_ROLES define P by account name, every other role not at all."""
    errors = []
    for role, role_config in sorted(roles.items()):
        base = ((config or {}).get("auth") or {}).get("identities") or {}
        added = {n: e or {} for n, e in (((role_config or {}).get("auth") or {}).get("identities") or {}).items() if n not in base}
        where = (paths or {}).get(role, f"profiles/{role}")
        errors += [f"{where}: {key}: true: remove it; {REQUIRED_FIX}" for key in flagged({"identities": added}) if "required" in key]
        identity = added.get(profile.lower())
        account = ((identity or {}).get("principal") or {}).get("account") or {}
        if role not in DNS_ROLES and identity is not None:
            errors.append(f"{where}: defines auth.identities.{profile}, but only {', '.join(DNS_ROLES)} reach the network account (E4f0 D1)")
        elif role in DNS_ROLES and ((identity or {}).get("kind") != "aws/permission-set" or account.get("id")
                                    or account.get("name") not in accounts
                                    or (identity.get("principal") or {}).get("name") not in DNS_PERMISSION_SETS):
            errors.append(f"{where}: auth.identities.{profile} must be kind aws/permission-set, principal.name one of"
                          f" {', '.join(DNS_PERMISSION_SETS)}, principal.account.name {' or '.join(sorted(accounts))}"
                          " and no account id (E4f0 D1)")
    return errors


def describe_profiles() -> tuple[dict, dict, list[str]]:
    """({role: config}, {role: path}, errors): `atmos describe config` under every repository profile `atmos profile
    list` finds: atmos.yaml's profiles.base_path (configurable, the highest precedence), .atmos/profiles/ and profiles/,
    any YAML file in the folder (a name found in an earlier location shadows the later ones; base_path does not replace
    profiles/); but the CI one (github, which lint describes as --profile-config). A user profile (xdg, ~/.config/atmos)
    has no repository content, but one sharing a repo name hides that copy from the list: ERROR, checked on disk. One describe per name checks what Atmos loads for it."""
    roles, paths, errors = {}, {}, []
    try:
        listed = json.loads(subprocess.check_output(["atmos", "profile", "list", "--format", "json"]))
    except (subprocess.CalledProcessError, ValueError):
        return roles, paths, ["atmos profile list --format json failed: no role profile was checked"]
    repo = [e for e in listed or [] if e.get("Name") != "github" and e.get("LocationType") != "xdg"]
    for entry in repo:
        name = entry.get("Name") or ""
        paths[name] = " + ".join(filter(None, (paths.get(name), os.path.relpath(entry.get("Path") or name))))
    try:  # profiles.base_path as Atmos loads it, with no profile selected
        described = json.loads(subprocess.check_output(["atmos", "describe", "config", "--format", "json"],
                                                       env={k: v for k, v in os.environ.items() if k != "ATMOS_PROFILE"}))
        base, root = (described.get("profiles") or {}).get("base_path"), described.get("cli_config_path") or "."
    except (subprocess.CalledProcessError, ValueError, AttributeError):
        return roles, paths, ["atmos describe config failed: no role profile was checked"]
    for entry in listed or []:
        # Atmos loads the first location by precedence and lists one entry per name, so an xdg entry hides a repo copy.
        # Relative to atmos.yaml's directory (cli_config_path) as Atmos resolves them; an absolute base_path stays.
        name, repo_dirs = entry.get("Name") or "", [os.path.join(root, d) for d in (base, ".atmos/profiles", "profiles") if d]
        if entry.get("LocationType") == "xdg" and any(os.path.isdir(os.path.join(d, name)) for d in repo_dirs):
            errors.append(f"repo profile {name} is shadowed by a user profile ({entry.get('Path')}): "
                          "unset XDG_CONFIG_HOME or remove it to check the repo copy")
    for name in sorted(paths):
        try:
            output = subprocess.check_output(["atmos", "describe", "config", "--format", "json"],
                                             env={**os.environ, "ATMOS_PROFILE": name})
            roles[name] = json.loads(output)
        except (subprocess.CalledProcessError, ValueError):
            errors.append(f"{paths[name]}: atmos describe config failed (ATMOS_PROFILE={name})")
    return roles, paths, errors


def profile_names(stacks: dict) -> tuple[set, set, list[str]]:
    """(settings.dns.profile values, settings.context.tenant values, errors): one profile, never present but empty."""
    names, tenants, errors, empty = set(), set(), [], []
    for stack_name, stack in sorted((stacks or {}).items()):
        for name, instance in sorted((((stack or {}).get("components") or {}).get("terraform") or {}).items()):
            settings = (instance or {}).get("settings") or {}
            if "profile" in (settings.get("dns") or {}) and not settings["dns"]["profile"]:
                empty.append(f"{stack_name}: {name}")
            names.add(dns_profile(instance))
            tenants.add((settings.get("context") or {}).get("tenant"))
    if empty:
        errors.append(f"settings.dns.profile is empty in {len(empty)} instance(s), e.g. {empty[0]}: set it, or remove it for"
                      " dns-primary (stacks/orgs/fnx/_defaults.yaml)")
    if len(names) > 1:
        errors.append(f"settings.dns.profile is {sorted(names)}: set one value (stacks/orgs/fnx/_defaults.yaml)")
    if len(tenants - {None}) != 1:  # dns-primary's account is <tenant>-network: one tenant names one account
        errors.append(f"settings.context.tenant is {sorted(tenants - {None})}: the stacks must share exactly one tenant")
    return names, tenants - {None}, errors


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", required=True, help="atmos describe config --format json output")
    parser.add_argument(
        "--profile-config", required=True, help="the same, with the CI profile and ATMOS_CI_ROLE_ARN set"
    )
    parser.add_argument(
        "--profile-config-unset", required=True, help="the same as --profile-config with ATMOS_CI_ROLE_ARN unset"
    )
    parser.add_argument(
        "--role-arn",
        default=os.environ.get("ATMOS_CI_ROLE_ARN"),
        help="the ATMOS_CI_ROLE_ARN --profile-config was described with (default: the env's)",
    )
    parser.add_argument("--dns-role-arn", default=os.environ.get("ATMOS_CI_DNS_ROLE_ARN"), help="the same, ATMOS_CI_DNS_ROLE_ARN")
    args = parser.parse_args(argv)
    if not args.role_arn:
        parser.error("--role-arn or ATMOS_CI_ROLE_ARN: the value --profile-config was described with")
    if not args.dns_role_arn or args.dns_role_arn == args.role_arn:
        parser.error("--dns-role-arn or ATMOS_CI_DNS_ROLE_ARN: the value --profile-config was described with, not --role-arn's")
    with open(args.config) as handle:
        config = json.load(handle)
    with open(args.profile_config) as handle:
        profile_config = json.load(handle)
    with open(args.profile_config_unset) as handle:
        unset_config = json.load(handle)
    stacks = json.load(sys.stdin)
    flags = ci_apply_role_arn.flag_errors(stacks)  # first: is_dns_consumer reads booleans
    if flags:
        print("\n".join(f"ERROR {error}" for error in flags))
        return 1
    defaults, in_config = check_config(config)
    defaults += check_stacks(stacks, in_config)
    names, tenants, name_errors = profile_names(stacks)
    defaults += name_errors
    dns = min(names or {ci_apply_role_arn.DNS_PROFILE})
    region = check_region(config, stacks)
    profile = check_profile(config, profile_config, unset_config, args.role_arn, args.dns_role_arn, dns)
    roles, paths, profile_errors = describe_profiles()
    profile += profile_errors + check_role_profiles(config, roles, dns, {f"{t}-{NETWORK_ACCOUNT_KEY}" for t in tenants}, paths)
    errors = defaults + region + profile
    for error in errors:
        print(f"ERROR {error}")
    if errors:
        why = []
        if defaults:
            why.append(
                "a committed default breaks CI, which cannot log in (only profiles/<role>/atmos.yaml may set one, E4d0)"
            )
        if profile:
            why.append("the CI profile must be an OIDC provider and a generic identity named by env")
        if region:
            why.append("the Identity Center provider's region must be the aws-identity-center stack's")
        print(f"{len(errors)} auth problem(s): {'; '.join(why)}")
        return 1
    print(
        "no auth default outside profiles/ and no required but on the DNS consumers, no profiles.default,"
        " the CI profile is an OIDC provider and a generic identity named by env plus the DNS identity, and the"
        " Identity Center provider's region is the aws-identity-center stack's"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
