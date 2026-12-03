"""Tests for check-auth-defaults.py (stdlib only): python3 -m unittest discover -s workflows/scripts/common"""
import contextlib
import copy
import importlib.util
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

_spec = importlib.util.spec_from_file_location(
    "check_auth_defaults", pathlib.Path(__file__).with_name("check-auth-defaults.py")
)
auth_defaults = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(auth_defaults)

AUTH = {
    "providers": {"fnx-sso": {"kind": "aws/iam-identity-center", "auto_provision_identities": True}},
    "identities": {"local-aws": {"kind": "aws/emulator", "emulator": "fnx-ue1-local-sandbox/aws"}},
}
CONFIG = {"profiles": {}, "auth": AUTH}


ROLE_ARN = "arn:aws:iam::000000000000:role/lint"
DNS_ROLE_ARN = "arn:aws:iam::000000000000:role/lint-dns"
CI_PROFILE_AUTH = {
    "providers": {"github-oidc": {"kind": "github/oidc", "spec": {"audience": "sts.amazonaws.com"}}},
    "identities": {
        "ci": {
            "kind": "aws/assume-role",
            "via": {"provider": "github-oidc"},
            # what Atmos resolves `!env ATMOS_CI_ROLE_ARN` to under the lint's dummy value
            "principal": {"assume_role": ROLE_ARN, "region": "us-east-1"},
        },
        # E4f0 D1: chained from ci, `!env ATMOS_CI_DNS_ROLE_ARN` under the lint's second dummy
        "dns-primary": {"kind": "aws/assume-role", "via": {"identity": "ci"},
                        "principal": {"assume_role": DNS_ROLE_ARN, "region": "us-east-1"}},
    },
}
# What `ATMOS_PROFILE=<role> atmos describe config` adds for each human role profile (E4f0 D1)
SSO_DNS = {"kind": "aws/permission-set", "via": {"provider": "fnx-sso"},
           "principal": {"name": "DNSRecordAdministratorAccess", "account": {"name": "fnx-network"}}}
ROLES = {role: {"auth": {"identities": {**AUTH["identities"], "fnx-dev/administratoraccess": {"default": True}, **extra}}}
         for role, extra in (("managers", {"dns-primary": SSO_DNS}), ("devops", {"dns-primary": SSO_DNS}), ("developers", {}))}


def with_profile(config, role=ROLE_ARN, dns_role=DNS_ROLE_ARN):
    """`atmos describe config` with the CI profile merged into atmos.yaml's auth (role: what the env resolves to)."""
    merged = copy.deepcopy(config)
    auth = merged.setdefault("auth", {})
    for kind, entries in copy.deepcopy(CI_PROFILE_AUTH).items():
        auth.setdefault(kind, {}).update(entries)
    auth["identities"]["ci"]["principal"]["assume_role"] = role
    auth["identities"]["dns-primary"]["principal"]["assume_role"] = dns_role
    return merged


def check_profile(config, merged, unset=None, profile="dns-primary"):
    """check_profile with the env-unset describe defaulting to a clean profile's (empty roles)."""
    unset = unset if unset is not None else with_profile(config, role="", dns_role="")
    return auth_defaults.check_profile(config, merged, unset, ROLE_ARN, DNS_ROLE_ARN, profile)


def flag(auth, kind, name, key):
    auth = copy.deepcopy(auth)
    auth[kind].setdefault(name, {})[key] = True
    return auth


def component(auth=AUTH, module=None, variables=None, profile=None, **metadata):
    return {"metadata": metadata, "atmos_stack_file": "orgs/fnx/dev/us-east-1", "auth": auth, "component": module,
            "vars": variables or {}, "settings": {"dns": {"profile": profile} if profile else {}, "context": {"tenant": "fnx"}}}


def stacks(**components):
    components = components or {"vpc/main": component(), "eks/main": component()}
    return {"fnx-ue1-dev": {"components": {"terraform": components}}}


REGION_CONFIG = {
    "auth": {"providers": {"fnx-sso": {"kind": "aws/iam-identity-center", "region": "us-east-1"}}}
}


def region_stacks(region):
    document = stacks()
    document["fnx-gbl-root"] = {
        "components": {
            "terraform": {
                "aws-identity-center": {"metadata": {"component": "aws-identity-center"}, "vars": {"region": region}}
            }
        }
    }
    return document


def run(config, document):
    errors, in_config = auth_defaults.check_config(config)
    return errors + auth_defaults.check_stacks(document, in_config)


class AuthDefaultsTest(unittest.TestCase):
    def test_no_default_passes(self):
        self.assertEqual(run(CONFIG, stacks()), [])

    def test_default_false_passes(self):
        auth = copy.deepcopy(AUTH)
        auth["identities"]["local-aws"]["default"] = False
        self.assertEqual(run({"auth": auth}, stacks(**{"vpc/main": component(auth)})), [])

    def test_atmos_yaml_default_is_reported_once_naming_file_key_and_fix(self):
        auth = flag(AUTH, "identities", "fnx-dev/TerraformApplyAccess", "default")
        errors = run({"auth": auth}, stacks(**{"vpc/main": component(auth), "eks/main": component(auth)}))
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("atmos.yaml: auth.identities.fnx-dev/TerraformApplyAccess.default: true"))
        self.assertIn("move it to profiles/<role>/atmos.yaml", errors[0])

    def test_required_identity_and_default_provider_fail(self):
        auth = flag(flag(AUTH, "identities", "local-aws", "required"), "providers", "fnx-sso", "default")
        errors = run({"auth": auth}, stacks())
        self.assertEqual(len(errors), 2)
        self.assertIn("auth.providers.fnx-sso.default: true", errors[0])
        self.assertIn("auth.identities.local-aws.required: true", errors[1])

    def test_profiles_default_fails(self):
        errors = run({"profiles": {"default": "devops"}, "auth": AUTH}, stacks())
        self.assertEqual(len(errors), 1)
        self.assertIn("profiles.default is 'devops'", errors[0])
        self.assertIn("ATMOS_PROFILE=<role>", errors[0])

    def test_default_with_profiles_default_names_the_profile_too(self):
        auth = flag(AUTH, "identities", "local-emu", "default")
        errors = run({"profiles": {"default": "devops"}, "auth": auth}, stacks())
        self.assertEqual(len(errors), 2)
        self.assertTrue(errors[1].startswith("atmos.yaml or profiles/devops/atmos.yaml (loaded by profiles.default):"))
        self.assertNotIn("move it to profiles", errors[1])

    def test_provider_region_equal_to_identity_center_stack_passes(self):
        self.assertEqual(auth_defaults.check_region(REGION_CONFIG, region_stacks("us-east-1")), [])

    def test_provider_region_differing_from_identity_center_stack_fails(self):
        errors = auth_defaults.check_region(REGION_CONFIG, region_stacks("eu-west-1"))
        self.assertEqual(len(errors), 1)
        self.assertIn("atmos.yaml: auth.providers.fnx-sso.region is 'us-east-1'", errors[0])
        self.assertIn("aws-identity-center in fnx-gbl-root (aws-identity-center) has vars.region 'eu-west-1'", errors[0])
        self.assertIn("set auth.providers.fnx-sso.region: eu-west-1 in atmos.yaml", errors[0])

    def test_provider_without_identity_center_instance_fails(self):
        errors = auth_defaults.check_region(REGION_CONFIG, stacks())
        self.assertEqual(len(errors), 1)
        self.assertIn("no aws-identity-center instance", errors[0])

    def test_abstract_identity_center_and_no_provider_are_ignored(self):
        abstract = region_stacks("eu-west-1")
        abstract["fnx-gbl-root"]["components"]["terraform"]["aws-identity-center"]["metadata"]["type"] = "abstract"
        self.assertEqual(len(auth_defaults.check_region(REGION_CONFIG, abstract)), 1)  # no real instance left
        self.assertEqual(auth_defaults.check_region({"auth": {}}, region_stacks("eu-west-1")), [])

    def test_stack_level_default_names_the_stack_file(self):
        bad = flag(AUTH, "identities", "fnx-dev/TerraformApplyAccess", "default")
        errors = run(CONFIG, stacks(**{"vpc/main": component(), "eks/main": component(bad)}))
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith("fnx-ue1-dev: auth.identities.fnx-dev/TerraformApplyAccess.default: true"))
        self.assertIn("stacks/orgs/fnx/dev/us-east-1.yaml or a file it imports", errors[0])
        self.assertIn("1 component(s), e.g. eks/main", errors[0])
        self.assertIn("move it to profiles/<role>/atmos.yaml", errors[0])

    def test_every_component_type_is_walked(self):
        bad = flag(AUTH, "identities", "local-aws", "default")
        document = {"fnx-ue1-dev": {"components": {"helmfile": {"app": component(bad)}}}}
        errors = run(CONFIG, document)
        self.assertEqual(len(errors), 1)
        self.assertIn("e.g. helmfile/app", errors[0])

    def test_abstract_instance_is_skipped(self):
        bad = flag(AUTH, "identities", "local-aws", "default")
        self.assertEqual(run(CONFIG, stacks(**{"vpc/defaults": component(bad, type="abstract")})), [])

    def main(self, config, document, profile_config=None):
        profile_config = profile_config if profile_config is not None else with_profile(config)
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name, content in (
                ("config", config),
                ("profile", profile_config),
                ("unset", with_profile(config, role="", dns_role="")),
            ):
                paths.append(pathlib.Path(tmp, name))
                paths[-1].write_text(json.dumps(content))
            out = io.StringIO()
            with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(document))), contextlib.redirect_stdout(out), \
                    mock.patch.object(auth_defaults, "describe_profiles", lambda: (ROLES, {}, [])):
                code = auth_defaults.main(
                    ["--config", str(paths[0]), "--profile-config", str(paths[1]), "--profile-config-unset",
                     str(paths[2]), "--role-arn", ROLE_ARN, "--dns-role-arn", DNS_ROLE_ARN]
                )
        return code, out.getvalue().splitlines()[-1]

    def test_ci_profile_passes(self):
        self.assertEqual(check_profile(CONFIG, with_profile(CONFIG)), [])

    def test_ci_profile_default_or_required_fails(self):
        for key, flag_kind, name in (
            ("default", "identities", "ci"),
            ("required", "identities", "ci"),
            ("default", "providers", "github-oidc"),
        ):
            merged = with_profile(CONFIG)
            merged["auth"] = flag(merged["auth"], flag_kind, name, key)
            errors = check_profile(CONFIG, merged)
            self.assertEqual(len(errors), 1, errors)
            fix = auth_defaults.REQUIRED_FIX if key == "required" else "CI selects the identity with ATMOS_IDENTITY=ci"
            self.assertTrue(errors[0].endswith(f"atmos.yaml: auth.{flag_kind}.{name}.{key}: true: remove it; {fix}"), errors[0])

    def test_ci_profile_default_in_atmos_yaml_is_not_blamed_on_the_profile(self):
        base = {"auth": flag(AUTH, "identities", "local-aws", "default")}
        self.assertEqual(check_profile(base, with_profile(base)), [])

    def test_ci_profile_provider_must_be_oidc_with_the_sts_audience(self):
        for change in ({"kind": "aws/iam-identity-center"}, {"spec": {}}, {"spec": {"audience": "other"}}):
            merged = with_profile(CONFIG)
            merged["auth"]["providers"]["github-oidc"].update(change)
            errors = check_profile(CONFIG, merged)
            self.assertEqual(len(errors), 1, errors)
            self.assertIn("kind: github/oidc and spec.audience: sts.amazonaws.com", errors[0])

    def test_ci_profile_identity_must_be_assume_role_via_its_provider(self):
        for change in ({"kind": "aws/user"}, {"via": {"provider": "fnx-sso"}}, {"via": {}}):
            merged = with_profile(CONFIG)
            merged["auth"]["identities"]["ci"].update(change)
            errors = check_profile(CONFIG, merged)
            self.assertEqual(len(errors), 1, errors)
            self.assertIn("kind: aws/assume-role and via.provider", errors[0])

    def test_ci_profile_role_must_come_from_the_env(self):
        for role in ("arn:aws:iam::123456789012:role/fnx-ue1-dev-ci-plan", "", None):
            merged = with_profile(CONFIG)
            merged["auth"]["identities"]["ci"]["principal"]["assume_role"] = role
            errors = check_profile(CONFIG, merged)
            self.assertEqual(len(errors), 1, errors)
            self.assertIn("with no default and no literal ARN", errors[0])

    def test_ci_profile_literal_hidden_as_the_env_default_fails(self):
        hidden = "arn:aws:iam::111111111111:role/x"
        merged = with_profile(CONFIG)  # env set: the default is not used, so it looks clean
        errors = check_profile(CONFIG, merged, with_profile(CONFIG, role=hidden, dns_role=""))  # env unset: the literal shows
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(f"to '{hidden}' with it unset", errors[0])
        self.assertIn("with no default and no literal ARN", errors[0])

    def test_ci_profile_role_not_following_the_env_fails_even_when_empty_unset(self):
        errors = check_profile(CONFIG, with_profile(CONFIG, role="arn:aws:iam::1:role/y"))
        self.assertEqual(len(errors), 1, errors)

    def test_ci_profile_editing_an_atmos_yaml_entry_is_told_apart(self):
        for kind, name, key in (("providers", "fnx-sso", "region"), ("identities", "local-aws", "default")):
            merged = with_profile(CONFIG)
            merged["auth"][kind][name] = {**merged["auth"][kind][name], key: "eu-west-1"}
            errors = check_profile(CONFIG, merged)
            self.assertEqual(len(errors), 1, errors)
            self.assertIn(f"auth.{kind}.{name} edits atmos.yaml's: don't change atmos.yaml's", errors[0])

    def test_ci_profile_key_outside_auth_fails(self):
        merged = with_profile(CONFIG)
        merged["profiles"] = {"default": "github"}
        errors = check_profile(CONFIG, merged)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("adds `profiles` outside `auth`", errors[0])

    def test_main_reads_the_expected_role_from_the_env_when_no_flag(self):
        env = {"ATMOS_CI_ROLE_ARN": ROLE_ARN, "ATMOS_CI_DNS_ROLE_ARN": DNS_ROLE_ARN}
        with mock.patch.dict(os.environ, env), mock.patch.object(auth_defaults, "describe_profiles", lambda: (ROLES, {}, [])), mock.patch.object(
            sys, "stdin", io.StringIO(json.dumps(region_stacks("us-east-1")))
        ), contextlib.redirect_stdout(io.StringIO()) as out, tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name, content in (("a", REGION_CONFIG), ("b", with_profile(REGION_CONFIG)), ("c", with_profile(REGION_CONFIG, "", ""))):
                paths.append(pathlib.Path(tmp, name))
                paths[-1].write_text(json.dumps(content))
            args = ["--config", str(paths[0]), "--profile-config", str(paths[1]), "--profile-config-unset", str(paths[2])]
            self.assertEqual(auth_defaults.main(args), 0, out.getvalue())
        # No DNS dummy, or the CI one reused (a dns-primary reading ATMOS_CI_ROLE_ARN would pass): refused.
        for env in ({}, {"ATMOS_CI_ROLE_ARN": ROLE_ARN}, {"ATMOS_CI_ROLE_ARN": ROLE_ARN, "ATMOS_CI_DNS_ROLE_ARN": ROLE_ARN}):
            with mock.patch.dict(os.environ, env, clear=True), self.assertRaises(SystemExit), \
                    contextlib.redirect_stderr(io.StringIO()):
                auth_defaults.main(args)

    def test_profile_that_adds_nothing_fails(self):
        errors = check_profile(CONFIG, CONFIG)
        self.assertEqual(len(errors), 2, errors)
        self.assertIn("no auth.identities.dns-primary (settings.dns.profile)", errors[0])
        self.assertIn("adds no auth provider or no identity", errors[1])

    def test_main_fails_on_a_bad_ci_profile_and_names_it(self):
        merged = with_profile(CONFIG)
        merged["auth"]["providers"]["github-oidc"]["spec"] = {}
        code, summary = self.main(CONFIG, stacks(), merged)
        self.assertEqual(code, 1)
        self.assertIn("the CI profile must be an OIDC provider", summary)

    def test_main_exit_codes(self):
        for config, document, code in (
            (REGION_CONFIG, region_stacks("us-east-1"), 0),
            (REGION_CONFIG, region_stacks("eu-west-1"), 1),
            ({"profiles": {"default": "devops"}}, stacks(), 1),
        ):
            self.assertEqual(self.main(config, document)[0], code)

    def test_summary_names_only_the_checks_that_fired(self):
        _, region_only = self.main(REGION_CONFIG, region_stacks("eu-west-1"))
        self.assertIn("region must be the aws-identity-center stack's", region_only)
        self.assertNotIn("committed default", region_only)
        _, default_only = self.main({"profiles": {"default": "devops"}}, stacks())
        self.assertIn("a committed default breaks CI", default_only)
        self.assertNotIn("region", default_only)
        both = {**REGION_CONFIG, "profiles": {"default": "devops"}}
        _, summary = self.main(both, region_stacks("eu-west-1"))
        self.assertTrue(summary.startswith("2 auth problem(s): a committed default breaks CI"))
        self.assertIn("; the Identity Center provider's region", summary)


REQUIRED = {"identities": {**AUTH["identities"], "dns-primary": {"required": True}}}


class DnsIdentityTest(unittest.TestCase):
    """E4f0 D1/D4/D5: the one `required`, its key, and the DNS identity in every profile."""

    def stack_errors(self, instance):
        return run(CONFIG, stacks(**{"aws-dns-delegated": instance}))

    def one(self, errors):
        self.assertEqual(len(errors), 1, errors)
        return errors[0]

    def test_required_on_a_dns_consumer_passes_whether_enabled_or_not(self):
        for enabled in (True, False, "false"):
            for instance in (component(REQUIRED, "aws-dns-delegated", enabled=enabled),
                             component(REQUIRED, "dns", {"dns_account_profile_name": "dns-primary"}, enabled=enabled),
                             component({"identities": {"dns-net": {"required": "true"}}}, "aws-dns-delegated",
                                       profile="dns-net", enabled=enabled)):
                with self.subTest(enabled=enabled, instance=instance):
                    self.assertEqual(self.stack_errors(instance), [])
        # The other way round, gated on enabled consumers: a disabled one need not carry it yet.
        self.assertEqual(self.stack_errors(component(AUTH, "aws-dns-delegated", enabled=False)), [])
        self.assertIn("aws-dns-delegated is an enabled DNS consumer without auth.identities.dns-primary.required",
                      *self.stack_errors(component(AUTH, "aws-dns-delegated")))

    def test_required_elsewhere_fails_with_the_pinned_fix(self):
        on_ci = {"identities": {**REQUIRED["identities"], "ci": {"required": True}}}
        for name, instance, key in (("eks/main", component(REQUIRED, "eks"), "dns-primary"),
                                    ("eks/main", component(REQUIRED, "dns", enabled=False), "dns-primary"),
                                    ("aws-dns-delegated", component(on_ci, "aws-dns-delegated"), "ci")):
            with self.subTest(name=name, key=key):
                errors = run(CONFIG, stacks(**{name: instance}))
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f"fnx-ue1-dev: auth.identities.{key}.required: true in the stack's auth section", errors[0])
                self.assertTrue(errors[0].endswith(auth_defaults.REQUIRED_FIX), errors[0])

    def test_a_key_other_than_settings_dns_profile_fails(self):
        errors = self.stack_errors(component(REQUIRED, "aws-dns-delegated", profile="dns-net"))
        self.assertEqual(len(errors), 2, errors)
        self.assertIn("aws-dns-delegated is an enabled DNS consumer without auth.identities.dns-net.required", errors[0])
        self.assertIn("auth.identities.dns-primary.required: true in the stack's auth section", errors[1])
        document = region_stacks("us-east-1")
        self.assertEqual(AuthDefaultsTest.main(self, REGION_CONFIG, document)[0], 0)
        document["fnx-ue1-dev"]["components"]["terraform"]["vpc/main"]["settings"]["dns"]["profile"] = "dns-net"
        self.assertEqual(AuthDefaultsTest.main(self, REGION_CONFIG, document)[0], 1)  # two values of settings.dns.profile

    def test_ci_profile_dns_identity_must_chain_from_ci_with_its_env_role(self):
        for change, why in (({"via": {"provider": "github-oidc"}}, "the one chained identity is dns-primary"),
                            ({"via": {"identity": "dns-primary"}}, "the one chained identity is dns-primary"),
                            ({"kind": "aws/permission-set"}, "the one chained identity is dns-primary"),
                            ({"principal": {"assume_role": "arn:aws:iam::123456789012:role/x"}}, "no literal ARN"),
                            ({"principal": {"assume_role": ROLE_ARN}}, "!env ATMOS_CI_DNS_ROLE_ARN"),
                            ({"required": True}, auth_defaults.REQUIRED_FIX)):
            with self.subTest(change=change):
                merged = with_profile(CONFIG)
                merged["auth"]["identities"]["dns-primary"].update(change)
                self.assertIn(why, self.one(check_profile(CONFIG, merged)))
        hidden = with_profile(CONFIG, role="", dns_role="arn:aws:iam::111111111111:role/x")  # a literal as the !env default
        self.assertIn("to 'arn:aws:iam::111111111111:role/x' with it unset", self.one(check_profile(CONFIG, with_profile(CONFIG), hidden)))
        errors = check_profile(CONFIG, with_profile(CONFIG), profile="dns-net")  # the key is not settings.dns.profile
        self.assertEqual(len(errors), 2, errors)
        self.assertIn("no auth.identities.dns-net (settings.dns.profile)", errors[0])

    def test_role_profiles_define_the_dns_identity_by_account_name_only_where_d1_says(self):
        self.assertEqual(auth_defaults.check_role_profiles(CONFIG, ROLES, "dns-primary"), [])
        dns_set = "DNSRecordAdministratorAccess"
        literal_id = {**SSO_DNS, "principal": {"name": dns_set, "account": {"name": "fnx-network", "id": "1"}}}
        other_account = {**SSO_DNS, "principal": {"name": dns_set, "account": {"name": "fnx-dev"}}}
        pinned = f"principal.name one of {dns_set}, principal.account.name fnx-network and no account id"
        sets = [{**SSO_DNS, "principal": {"name": name, "account": {"name": "fnx-network"}}}
                for name in ("AdministratorAccess", "ReadOnlyAccess", "DNSAdministratorAccess")]  # E4f4c: the DNS set only
        for role, identity, why in (("managers", None, "dns-primary must be kind aws/permission-set"),  # None: undefined
                                    ("devops", literal_id, pinned), ("devops", other_account, pinned),
                                    *(("managers", wrong, pinned) for wrong in sets),
                                    ("managers", {**SSO_DNS, "required": True}, auth_defaults.REQUIRED_FIX),
                                    ("developers", SSO_DNS, "but only managers, devops")):
            with self.subTest(role=role, identity=identity):
                roles = copy.deepcopy(ROLES)
                roles[role]["auth"]["identities"]["dns-primary"] = identity
                error = self.one(auth_defaults.check_role_profiles(CONFIG, roles, "dns-primary"))
                self.assertTrue(error.startswith(f"profiles/{role}: ") and why in error, error)

    def test_an_empty_settings_dns_profile_fails(self):
        document = stacks(**{"vpc/main": component(), "eks/main": component()})
        for name in ("eks/main", "vpc/main"):
            document["fnx-ue1-dev"]["components"]["terraform"][name]["settings"]["dns"]["profile"] = ""
        names, tenants, errors = auth_defaults.profile_names(document)
        self.assertEqual((names, tenants), ({"dns-primary"}, {"fnx"}))
        self.assertEqual(errors, ["settings.dns.profile is empty in 2 instance(s), e.g. fnx-ue1-dev: eks/main: set it, or"
                                  " remove it for dns-primary (stacks/orgs/fnx/_defaults.yaml)"])

    def test_the_stacks_share_exactly_one_tenant(self):
        """dns-primary's account is <tenant>-network (#578 review): two tenants, or none, name no one account."""
        document = stacks(**{"vpc/main": component(), "eks/main": component()})
        self.assertEqual(auth_defaults.profile_names(document)[1:], ({"fnx"}, []))
        for tenant in ("acme", None):
            with self.subTest(tenant=tenant):
                for name in ("eks/main",) if tenant else ("eks/main", "vpc/main"):
                    document["fnx-ue1-dev"]["components"]["terraform"][name]["settings"]["context"]["tenant"] = tenant
                errors = auth_defaults.profile_names(document)[2]
                want = "['acme', 'fnx']" if tenant else "[]"
                self.assertEqual(errors, [f"settings.context.tenant is {want}: the stacks must share exactly one tenant"])

    def test_shadow_probe_resolves_against_cli_config_path_and_covers_github(self):
        """#583 review: dirs join cli_config_path (an absolute base_path stays); a user profile named github shadows CI's."""
        for base, present, shadowed in (("p2", "/cfg/p2/github", True), ("/abs", "/abs/github", True),
                                        ("p2", "p2/github", False), ("p2", "profiles/github", False)):
            listed = [{"Name": "github", "Path": "/u/github", "LocationType": "xdg"}]

            def atmos(cmd, env=None):
                if cmd[1] == "profile":
                    return json.dumps(listed)
                return json.dumps({"profiles": {"base_path": base}, "cli_config_path": "/cfg"})

            with self.subTest(base=base, present=present), mock.patch.object(auth_defaults.subprocess, "check_output", atmos), \
                    mock.patch.object(auth_defaults.os.path, "isdir", lambda path: path == present):
                roles, paths, errors = auth_defaults.describe_profiles()
            self.assertEqual((roles, paths), ({}, {}))  # github is never described as a role profile
            self.assertEqual(len(errors), int(shadowed), errors)
            if shadowed:
                self.assertIn("repo profile github is shadowed by a user profile (/u/github)", errors[0])

    def test_every_repo_profile_atmos_lists_is_described_but_github_and_xdg_ones(self):
        """`atmos profile list` finds profiles/<role> (any YAML file in it, #578 review: profiles/zz/auth.yaml),
        .atmos/profiles/<role> (project-hidden) and profiles.base_path (configurable, the highest precedence, #579
        review: p2/managers shadows profiles/managers); only xdg is skipped. A failed describe or list is an error."""
        described = []
        listed = [{"Name": n, "Path": f"/r/{d}/{n}", "LocationType": t} for n, d, t in (
            ("github", "profiles", "project"), ("managers", "profiles", "project"), ("zz", "profiles", "project"),
            ("dotted", ".atmos/profiles", "project-hidden"), ("broken", "profiles", "project"), ("mine", "u", "xdg"),
            ("managers", "p2", "configurable"), ("extra", "p2", "configurable"), ("zz", "u", "xdg"))]

        def atmos(cmd, env=None):
            if cmd[1] == "profile":
                return json.dumps(listed)
            if "ATMOS_PROFILE" not in env:
                return json.dumps({"profiles": {"base_path": "p2"}, "cli_config_path": "/cfg"})
            described.append(env["ATMOS_PROFILE"])
            if env["ATMOS_PROFILE"] == "broken":
                raise auth_defaults.subprocess.CalledProcessError(1, cmd)
            return json.dumps({"auth": {"identities": {"x": {"required": True}}}})

        with mock.patch.object(auth_defaults.subprocess, "check_output", atmos), contextlib.redirect_stdout(io.StringIO()) as out, \
                mock.patch.object(auth_defaults.os.path, "relpath", lambda path: path[3:]), \
                mock.patch.object(auth_defaults.os.path, "isdir", lambda path: path in ("/cfg/profiles/zz", "/cfg/p2/managers")):
            roles, paths, errors = auth_defaults.describe_profiles()
        # Once per name (what Atmos loads for it); never github (lint's own), never an xdg one.
        self.assertEqual(described, ["broken", "dotted", "extra", "managers", "zz"])
        self.assertEqual(sorted(roles), ["dotted", "extra", "managers", "zz"])
        self.assertEqual(paths["managers"], "profiles/managers + p2/managers")  # the shadowing copy is named too
        self.assertEqual(errors[1], "profiles/broken: atmos describe config failed (ATMOS_PROFILE=broken)")
        self.assertEqual(out.getvalue(), "")
        # An xdg entry of a repo name (found on disk in base_path, .atmos/profiles or profiles/) is an ERROR; "mine" has none.
        self.assertEqual(errors[:1], ["repo profile zz is shadowed by a user profile (/r/u/zz): "
                                      "unset XDG_CONFIG_HOME or remove it to check the repo copy"])
        found = " ".join(auth_defaults.check_role_profiles(CONFIG, roles, "dns-primary", paths=paths))
        self.assertIn(".atmos/profiles/dotted: auth.identities.x.required: true", found)
        self.assertIn("profiles/zz: auth.identities.x.required: true", found)

        def failed(cmd, env=None):
            raise auth_defaults.subprocess.CalledProcessError(1, cmd)

        with mock.patch.object(auth_defaults.subprocess, "check_output", failed):
            self.assertEqual(auth_defaults.describe_profiles(),
                             ({}, {}, ["atmos profile list --format json failed: no role profile was checked"]))

if __name__ == "__main__":
    unittest.main()
