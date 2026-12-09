"""Tests for ci-apply-role-arn.py (stdlib only): python3 -m unittest discover -s workflows/scripts/common"""
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

_spec = importlib.util.spec_from_file_location(
    "ci_apply_role_arn", pathlib.Path(__file__).with_name("ci-apply-role-arn.py")
)
ci_apply_role_arn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci_apply_role_arn)

# The vendored abstract's label (stacks/catalog/_base/vendored.yaml): tenant first.
LABEL_ORDER = ["tenant", "environment", "stage", "name", "attributes"]


REGIONS = {"ue1": "us-east-1", "ue2": "us-east-2", "ew1": "eu-west-1", "ec1": "eu-central-1"}


def ci(account="123456789012", kind="apply", stage="prod", environment="ue1", metadata=None, **overrides):
    """`atmos describe component aws-iam-role/ci-<kind>` output, as catalog/aws-iam-role/ci.yaml renders it."""
    variables = {
        "enabled": True, "github_oidc_provider_enabled": True, "trusted_github_repos": ["hemzaz/tf-atmos:master"],
        "tenant": "fnx", "environment": environment, "stage": stage, "name": f"ci-{kind}",
        "context": {"enabled": True, "tenant": "fnx", "environment": environment, "stage": stage, "name": None,
                    "delimiter": None, "attributes": [], "label_order": LABEL_ORDER, "label_value_case": None},
    }
    variables.update(overrides)
    variables.setdefault("region", REGIONS.get(environment, "us-east-1"))
    return {"settings": {"environment": {"account_id": account}}, "vars": variables, "metadata": metadata or {}}


class ApplyRoleArnTest(unittest.TestCase):
    def test_arn_is_the_stack_apply_role(self):
        # The name the backend's prod_write role trusts (stacks/orgs/fnx/root/us-east-1.yaml)
        self.assertEqual(
            ci_apply_role_arn.role_arn(ci()),
            "arn:aws:iam::123456789012:role/fnx-ue1-prod-ci-apply",
        )
        self.assertEqual(ci_apply_role_arn.role_arn(ci(), "apply"), ci_apply_role_arn.role_arn(ci()))

    def test_role_without_github_trust_fails(self):
        for bad in (ci(github_oidc_provider_enabled=False), ci(trusted_github_repos=[]), ci(enabled=False),
                    ci(metadata={"enabled": False})):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "does not create an apply role"):
                ci_apply_role_arn.role_arn(bad)

    def test_disabled_context_fails(self):
        bad = ci()
        del bad["vars"]["enabled"]
        bad["vars"]["context"]["enabled"] = False
        with self.assertRaisesRegex(ValueError, "does not create an apply role"):
            ci_apply_role_arn.role_arn(bad)

    def test_string_booleans_are_read_like_terraform(self):
        for value in ("false", "0"):
            with self.subTest(vars_enabled=value), self.assertRaisesRegex(ValueError, "does not create an apply role"):
                ci_apply_role_arn.role_arn(ci(enabled=value))
            with self.subTest(metadata_enabled=value), self.assertRaisesRegex(ValueError, "does not create an apply role"):
                ci_apply_role_arn.role_arn(ci(metadata={"enabled": value}))
        context_only = ci()
        del context_only["vars"]["enabled"]
        context_only["vars"]["context"]["enabled"] = "false"
        with self.assertRaisesRegex(ValueError, "does not create an apply role"):
            ci_apply_role_arn.role_arn(context_only)
        for value in ("true", "1", True):
            with self.subTest(enabled=value):
                self.assertEqual(ci_apply_role_arn.role_arn(ci(enabled=value, metadata={"enabled": value})),
                                 "arn:aws:iam::123456789012:role/fnx-ue1-prod-ci-apply")

    def test_an_unparseable_enabled_fails_loudly(self):
        for bad, where in ((ci(enabled="maybe"), "vars.enabled"), (ci(metadata={"enabled": "maybe"}), "metadata.enabled"),
                           (ci(enabled=1), "vars.enabled"), (ci(enabled="False "), "vars.enabled"),
                           (ci(metadata={"enabled": "TRUE"}), "metadata.enabled"), (ci(enabled=" true"), "vars.enabled")):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, where + r" is .* not a boolean"):
                ci_apply_role_arn.role_arn(bad)

    def test_github_oidc_provider_enabled_reads_a_rendered_string(self):
        self.assertEqual(ci_apply_role_arn.role_arn(ci(github_oidc_provider_enabled="true")),
                         "arn:aws:iam::123456789012:role/fnx-ue1-prod-ci-apply")
        with self.assertRaisesRegex(ValueError, "does not create an apply role"):
            ci_apply_role_arn.role_arn(ci(github_oidc_provider_enabled="false"))
        with self.assertRaisesRegex(ValueError, "vars.github_oidc_provider_enabled is 'yes'"):
            ci_apply_role_arn.role_arn(ci(github_oidc_provider_enabled="yes"))

    def test_flag_default_is_for_none_only(self):
        self.assertIs(ci_apply_role_arn.flag(None, "x", True), True)
        self.assertIsNone(ci_apply_role_arn.flag(None, "x"))
        self.assertIs(ci_apply_role_arn.flag("false", "x", True), False)
        for value in ("True", "False", "TRUE", " true", "false ", 1, 0, "yes"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "x is .* not a boolean"):
                ci_apply_role_arn.flag(value, "x", True)
        for value, expected in (("1", True), ("0", False), ("true", True), (False, False)):
            self.assertIs(ci_apply_role_arn.flag(value, "x"), expected)

    def test_is_deployable_reads_a_string_enabled(self):
        for metadata, expected in (({}, True), ({"enabled": "false"}, False), ({"enabled": "true"}, True),
                                   ({"enabled": False}, False), ({"type": "abstract"}, False)):
            with self.subTest(metadata=metadata):
                self.assertIs(ci_apply_role_arn.is_deployable({"metadata": metadata}), expected)
        self.assertIs(ci_apply_role_arn.is_deployable({}), True)
        with self.assertRaisesRegex(ValueError, "metadata.enabled is 'no'"):
            ci_apply_role_arn.is_deployable({"metadata": {"enabled": "no"}})

    def test_unrendered_or_bad_values_fail(self):
        for bad in (ci(account="{{ .settings.environment.account_id }}"), ci(name="x" * 70), ci(account="")):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "invalid role ARN"):
                ci_apply_role_arn.role_arn(bad)

    def test_a_role_path_fails(self):
        with self.assertRaisesRegex(ValueError, "role path"):
            ci_apply_role_arn.role_arn(ci(path="/ci/"))


class RoleNameTest(unittest.TestCase):
    """The null-label id the vendored component names the role with (use_fullname)."""

    def test_var_over_context_and_label_order(self):
        role = ci()
        role["vars"]["environment"] = None  # null var: the context's field
        self.assertEqual(ci_apply_role_arn.role_name(role), "fnx-ue1-prod-ci-apply")

    def test_lane_prefix_is_the_environment(self):
        # A lane's settings.prefix (ue1-<name>) is the vendored environment: the lane form.
        self.assertEqual(ci_apply_role_arn.role_name(ci(environment="ue1-webapp", stage="fixtures")),
                         "fnx-ue1-webapp-fixtures-ci-apply")

    def test_attributes_delimiter_case_and_short_name(self):
        role = ci(attributes=["x"])
        role["vars"]["context"].update({"attributes": ["y"], "delimiter": "_", "label_value_case": "upper"})
        # null-label: the context's attributes first, then the var's
        self.assertEqual(ci_apply_role_arn.role_name(role), "FNX_UE1_PROD_CI-APPLY_Y_X")
        self.assertEqual(ci_apply_role_arn.role_name(ci(use_fullname=False)), "ci-apply")

    def test_use_fullname_defaults_true_and_reads_string_forms(self):
        for value, expected in ((None, True), (True, True), ("true", True), (False, False), ("false", False),
                                ("0", False), ("1", True)):
            with self.subTest(value=value):
                self.assertIs(ci_apply_role_arn.uses_fullname(ci(use_fullname=value)), expected)
        for value in ("yes", 1, "False", " false"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "vars.use_fullname is .* not a boolean"):
                ci_apply_role_arn.uses_fullname(ci(use_fullname=value))

    def test_null_label_default_order_without_a_context_order(self):
        role = ci()
        del role["vars"]["context"]["label_order"]
        # null-label 0.25.0's default order: namespace (unset), environment, stage, name; no tenant.
        self.assertEqual(ci_apply_role_arn.role_name(role), "ue1-prod-ci-apply")


class NullLabelParityTest(unittest.TestCase):
    """Each case is a deliberately bad input for one way the name once drifted from null-label 0.25.0."""

    def test_special_characters_are_removed_per_label(self):
        # (b) default regex_replace_chars /[^-a-zA-Z0-9]/ on each value: an underscore or dot is dropped
        self.assertEqual(ci_apply_role_arn.role_name(ci(environment="ue1_web.app", name="ci_apply")),
                         "fnx-ue1webapp-prod-ciapply")
        self.assertEqual(ci_apply_role_arn.role_name(ci(attributes=["a_b"])), "fnx-ue1-prod-ci-apply-ab")

    def test_a_label_that_cleans_to_empty_is_left_out(self):
        self.assertEqual(ci_apply_role_arn.role_name(ci(stage="__")), "fnx-ue1-ci-apply")

    def test_regex_replace_chars_var_beats_context_and_context_beats_default(self):
        role = ci(environment="ue1_x", regex_replace_chars="/[q]/")
        self.assertEqual(ci_apply_role_arn.role_name(role), "fnx-ue1_x-prod-ci-apply")
        role = ci(environment="ue1_x")
        role["vars"]["context"]["regex_replace_chars"] = "/[_]/"
        self.assertEqual(ci_apply_role_arn.role_name(role), "fnx-ue1x-prod-ci-apply")
        role["vars"]["regex_replace_chars"] = "/[^-a-zA-Z0-9_]/"  # var over context
        self.assertEqual(ci_apply_role_arn.role_name(role), "fnx-ue1_x-prod-ci-apply")

    def test_an_empty_delimiter_is_kept(self):
        # (c) delimiter: "" joins with nothing; only null falls back to "-"
        self.assertEqual(ci_apply_role_arn.role_name(ci(delimiter="")), "fnxue1prodci-apply")
        role = ci()
        role["vars"]["context"]["delimiter"] = ""
        self.assertEqual(ci_apply_role_arn.role_name(role), "fnxue1prodci-apply")
        self.assertEqual(ci_apply_role_arn.role_name(ci(delimiter=None)), "fnx-ue1-prod-ci-apply")

    def test_attributes_are_context_then_var_distinct_and_compact(self):
        # (d) null-label: compact(distinct(concat(context, var)))
        role = ci(attributes=["v1", "", "dup", "v2"])
        role["vars"]["context"]["attributes"] = ["c1", "dup", ""]
        self.assertEqual(ci_apply_role_arn.role_name(role), "fnx-ue1-prod-ci-apply-c1-dup-v1-v2")

    def test_attributes_distinct_after_cleaning_and_casing(self):
        self.assertEqual(ci_apply_role_arn.role_name(ci(attributes=["A_b", "ab", "AB"])), "fnx-ue1-prod-ci-apply-ab")

    def test_label_value_case_lowers_each_value_by_default(self):
        # null-label's default label_value_case is lower; uppercase values are lowered
        self.assertEqual(ci_apply_role_arn.role_name(ci(stage="PROD", attributes=["X"])), "fnx-ue1-prod-ci-apply-x")

    def test_label_value_case_none_title_upper_and_unknown(self):
        for case, expected in (("none", "fnx-uE1-Prod-ci-Apply"), ("title", "Fnx-Ue1-Prod-Ci-Apply"),
                               ("upper", "FNX-UE1-PROD-CI-APPLY"), ("bogus", "fnx-ue1-prod-ci-apply")):
            with self.subTest(case=case):
                self.assertEqual(ci_apply_role_arn.role_name(ci(environment="uE1", stage="Prod", name="ci-Apply",
                                                                label_value_case=case)), expected)

    def test_without_use_fullname_the_name_is_the_cleaned_cased_label(self):
        # iam-role names the role module.this.name when use_fullname is false
        self.assertEqual(ci_apply_role_arn.role_name(ci(name="CI_Apply", use_fullname=False)), "ciapply")
        role = ci(name=None, use_fullname=False)
        role["vars"]["context"]["name"] = "ctx"
        self.assertEqual(ci_apply_role_arn.role_name(role), "ctx")
        self.assertEqual(ci_apply_role_arn.role_name(ci(name=None, use_fullname=False)), "")
        for value, expected in ((0, "0"), (False, "false")):  # Terraform keeps them as strings, not ""
            self.assertEqual(ci_apply_role_arn.role_name(ci(name=value, use_fullname=False)), expected)

    def test_numeric_and_bool_attributes_are_kept_as_terraform_strings(self):
        self.assertEqual(ci_apply_role_arn.role_name(ci(attributes=[0, True, False, ""])), "fnx-ue1-prod-ci-apply-0-true-false")

    def test_empty_label_order_falls_back_to_the_default(self):
        # null-label: coalescelist(label_order, default order), which has no tenant
        self.assertEqual(ci_apply_role_arn.role_name(ci(label_order=[])), "ue1-prod-ci-apply")


class RegionPatternTest(unittest.TestCase):
    def test_accepts_regions_with_multi_digit_numbers(self):
        for region in ("us-east-1", "eu-west-10", "ap-southeast-12", "us-gov-west-1"):
            with self.subTest(region=region):
                self.assertTrue(ci_apply_role_arn.REGION.match(region))

    def test_rejects_malformed_regions(self):
        for region in ("us-east-", "us-east", "us_east_1", "US-east-1", "us-east-1x", "x us-east-1", "us-east-1\n", "-1"):
            with self.subTest(region=region):
                self.assertIsNone(ci_apply_role_arn.REGION.match(region))


class PlanRoleArnTest(unittest.TestCase):
    def test_arn_is_the_stack_accounts_plan_role(self):
        # Each stack's own account and name: staging no longer plans with dev's role.
        self.assertEqual(
            ci_apply_role_arn.role_arn(ci(account="210987654321", kind="plan", stage="staging"), "plan"),
            "arn:aws:iam::210987654321:role/fnx-ue1-staging-ci-plan",
        )

    def test_disabled_oidc_fails(self):
        with self.assertRaisesRegex(ValueError, "does not create a plan role"):
            ci_apply_role_arn.role_arn(ci(kind="plan", github_oidc_provider_enabled=False), "plan")

    def test_bad_values_fail(self):
        with self.assertRaisesRegex(ValueError, "invalid role ARN"):
            ci_apply_role_arn.role_arn(ci(account="{{ .settings.environment.account_id }}", kind="plan"), "plan")

    def test_unknown_kind_fails(self):
        with self.assertRaisesRegex(ValueError, "unknown role kind"):
            ci_apply_role_arn.role_arn(ci(), "admin")


class MainTest(unittest.TestCase):
    def run_main(self, check_output, *argv):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"STACK": "fnx-ue1-root"}, clear=False), \
                mock.patch.object(sys, "argv", ["ci-apply-role-arn.py", *argv]), \
                mock.patch.object(ci_apply_role_arn.subprocess, "check_output", check_output), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            os.environ.pop("GITHUB_OUTPUT", None)
            os.environ.pop("COMPONENT", None)
            return ci_apply_role_arn.main(), out.getvalue()

    def test_stack_without_the_ci_role_fails_with_an_annotation(self):
        def describe_fails(cmd):
            raise subprocess.CalledProcessError(1, cmd)

        for argv, instance in (((), "aws-iam-role/ci-apply"), (("--kind", "plan"), "aws-iam-role/ci-plan")):
            with self.subTest(argv=argv):
                rc, out = self.run_main(describe_fails, *argv)
                self.assertEqual(rc, 1)
                self.assertEqual(out, f"::error::fnx-ue1-root: no {instance} instance (atmos describe failed)\n")

    def test_resolved_role_is_printed(self):
        seen = []

        def describe(cmd):
            seen.append(cmd[3])
            return json.dumps(ci(kind="plan"))

        rc, out = self.run_main(describe, "--kind", "plan")
        self.assertEqual(rc, 0)
        self.assertEqual(seen, ["aws-iam-role/ci-plan"])
        self.assertEqual(out, "fnx-ue1-root: arn:aws:iam::123456789012:role/fnx-ue1-prod-ci-plan\n")

    def test_github_output_carries_the_arn_and_the_stack_region(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp, "out")
            with mock.patch.dict(os.environ, {"STACK": "fnx-ew1-prod", "GITHUB_OUTPUT": str(path)}), \
                    mock.patch.object(sys, "argv", ["ci-apply-role-arn.py", "--kind", "plan"]), \
                    mock.patch.object(ci_apply_role_arn.subprocess, "check_output",
                                      lambda cmd: json.dumps(ci(kind="plan", environment="ew1"))), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                os.environ.pop("COMPONENT", None)
                self.assertEqual(ci_apply_role_arn.main(), 0)
            self.assertEqual(path.read_text(),
                             "arn=arn:aws:iam::123456789012:role/fnx-ew1-prod-ci-plan\nregion=eu-west-1\ndns_arn=\n")

    def test_an_unresolvable_region_fails_loudly(self):
        for region in (None, "", "us_east_1", "Europe", 5):
            with self.subTest(region=region):
                bad = ci(kind="plan", region=region)
                rc, out = self.run_main(lambda cmd: json.dumps(bad), "--kind", "plan")
                self.assertEqual(rc, 1)
                self.assertIn("::error::fnx-ue1-root: cannot resolve the stack's region", out)
        gone = ci(kind="plan")
        del gone["vars"]["region"]
        rc, out = self.run_main(lambda cmd: json.dumps(gone), "--kind", "plan")
        self.assertEqual(rc, 1)
        self.assertIn("cannot resolve the stack's region", out)


NET_ID = "111111111111"
STAGE_IDS = {"dev": "222222222222", "staging": "333333333333", "prod": "444444444444"}


def dns_role(kind, stage, enabled=True, **variables):
    """`atmos describe component aws-iam-role/dns-<kind>-<stage> -s fnx-ue1-network` (catalog/aws-iam-role/dns-delegation)."""
    return {"component": "aws-iam-role", "metadata": {"enabled": enabled},
            "settings": {"environment": {"account_id": NET_ID}, "dns": {"delegated_stage": stage}},
            "vars": {"enabled": True, "name": f"dns-{kind}-{stage}", **variables, "context": {
                "tenant": "fnx", "environment": "ue1", "stage": "network", "label_order": LABEL_ORDER}}}


def consumer(module, stage, metadata=None, **variables):
    """A component of a stage stack, as describe renders settings.dns.stack (stacks/orgs/fnx/_defaults.yaml)."""
    return {"component": module, "metadata": metadata or {}, "vars": variables,
            "settings": {"context": {"stage": stage}, "dns": {"stack": "fnx-ue1-network"}}}


class DnsArnTest(unittest.TestCase):
    """E4f3: the derive's dns_arn, the role the dns-primary identity assumes, and E4f0 D3's early error."""

    def run_main(self, stack, component, instances, kind):
        """main() against a fake describe of {(component, stack): instance}: (rc, stdout, stderr, $GITHUB_OUTPUT)."""
        stage = stack.split("-")[2]
        instances = {(f"aws-iam-role/ci-{kind}", stack): ci(kind=kind, stage=stage, environment=stack.split("-")[1],
                                                             account=STAGE_IDS.get(stage, "555555555555")), **instances}

        self.described = []

        def describe(cmd):
            self.described.append(cmd[3])
            if (cmd[3], cmd[5]) not in instances:
                raise subprocess.CalledProcessError(1, cmd)
            return json.dumps(instances[(cmd[3], cmd[5])])

        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp, "out")
            with mock.patch.dict(os.environ, {"STACK": stack, "GITHUB_OUTPUT": str(path), "COMPONENT": component or ""}), \
                    mock.patch.object(sys, "argv", ["ci-apply-role-arn.py", "--kind", kind]), \
                    mock.patch.object(ci_apply_role_arn.subprocess, "check_output", describe), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = ci_apply_role_arn.main()
            return rc, out.getvalue(), err.getvalue(), path.read_text() if path.exists() else ""

    def test_each_stage_and_kind_gets_its_network_role(self):
        for stage in STAGE_IDS:
            for kind in ci_apply_role_arn.KINDS:
                with self.subTest(stage=stage, kind=kind):
                    stack, other = f"fnx-ue1-{stage}", "apply" if kind == "plan" else "plan"
                    rc, out, err, output = self.run_main(stack, "aws-dns-delegated", {
                        ("aws-dns-delegated", stack): consumer("aws-dns-delegated", stage),
                        (f"aws-iam-role/dns-{kind}-{stage}", "fnx-ue1-network"): dns_role(kind, stage),
                        # The other kind's role is broken: a job of one kind never reads it.
                        (f"aws-iam-role/dns-{other}-{stage}", "fnx-ue1-network"): dns_role(other, stage, enabled=False),
                    }, kind)
                    arn = f"arn:aws:iam::{NET_ID}:role/fnx-ue1-network-dns-{kind}-{stage}"
                    self.assertEqual(rc, 0, out)
                    # stdout is the one CI ARN line, as before (scripts/check-stack-samples.sh reads it).
                    self.assertEqual(out, f"{stack}: arn:aws:iam::{STAGE_IDS[stage]}:role/{stack}-ci-{kind}\n")
                    self.assertEqual(err, f"{stack}: dns_arn={arn}\n")
                    self.assertTrue(output.endswith(f"\ndns_arn={arn}\n"), output)

    def test_a_house_dns_with_a_dns_account_role_or_profile_is_a_consumer(self):
        """E4f5b moves network/main from dns_account_assume_role_arn to dns_account_profile_name (exclusive)."""
        role = {("aws-iam-role/dns-plan-dev", "fnx-ue1-network"): dns_role("plan", "dev")}
        for variables in ({"dns_account_assume_role_arn": f"arn:aws:iam::{NET_ID}:role/x"}, {"dns_account_profile_name": "dns-primary"}):
            with self.subTest(variables):
                main = consumer("dns", "dev", **variables)
                rc, _, err, _ = self.run_main("fnx-ue1-dev", "network/main", {("network/main", "fnx-ue1-dev"): main, **role}, "plan")
                self.assertEqual((rc, err), (0, f"fnx-ue1-dev: dns_arn=arn:aws:iam::{NET_ID}:role/fnx-ue1-network-dns-plan-dev\n"))

    def test_other_components_eu_stacks_and_lanes_get_none(self):
        for stack, component, instance in (
                ("fnx-ue1-dev", None, None),
                ("fnx-ue1-dev", "eks/main", consumer("eks", "dev")),
                ("fnx-ue1-dev", "network/main", consumer("dns", "dev")),  # aws.dns_account assumes no role
                ("fnx-ue1-dev", "aws-dns-delegated", consumer("aws-dns-delegated", "dev", metadata={"enabled": False})),
                ("fnx-ue1-dev-alice", "network/main", consumer("dns", "dev")),  # a lane
                ("fnx-ew1-prod", "network/main", consumer("dns", "prod")),  # EU: its own apex (B5), no consumer
        ):
            for kind in ci_apply_role_arn.KINDS:
                with self.subTest(stack=stack, component=component, kind=kind):
                    rc, out, err, output = self.run_main(stack, component, {(component, stack): instance} if component else {}, kind)
                    self.assertEqual(rc, 0, out)
                    self.assertEqual(err, f"{stack}: dns_arn=\n")
                    self.assertTrue(output.endswith("\ndns_arn=\n"), output)

    def test_a_missing_or_disabled_role_fails_early_and_actionably(self):
        for case, role in (("disabled", dns_role("apply", "prod", enabled="false")), ("missing", None),
                           ("no fullname", dns_role("apply", "prod", use_fullname=False)),
                           ("a path", dns_role("apply", "prod", path="/dns/"))):
            with self.subTest(case):
                instances = {("aws-dns-delegated", "fnx-ue1-prod"): consumer("aws-dns-delegated", "prod")}
                if role is not None:
                    instances[("aws-iam-role/dns-apply-prod", "fnx-ue1-network")] = role
                rc, out, err, output = self.run_main("fnx-ue1-prod", "aws-dns-delegated", instances, "apply")
                self.assertEqual((rc, err, output), (1, "", ""))
                why = "is missing or disabled" if case in ("disabled", "missing") else \
                    "is not named by its null-label id at path / (use_fullname, path)"
                self.assertEqual(out, "::error::fnx-ue1-prod: aws-dns-delegated needs aws-iam-role/dns-apply-prod in "
                                      f"fnx-ue1-network (enabled; settings.dns.stack), which {why}. Enable that instance "
                                      "(catalog/aws-iam-role/dns-delegation) before the consumer\n")

    def test_a_component_not_in_the_stack_fails(self):
        rc, out, _, _ = self.run_main("fnx-ue1-dev", "aws-dns-delegated", {}, "plan")
        self.assertEqual((rc, out), (1, "::error::fnx-ue1-dev: no aws-dns-delegated instance (atmos describe failed)\n"))

    def test_a_bad_component_name_is_refused_before_describe(self):
        for bad in ("-s", "../x", "a b", "a;b", "/abs", "x\n"):
            with self.subTest(bad=bad):
                rc, out, _, _ = self.run_main("fnx-ue1-dev", bad, {}, "plan")
                self.assertEqual(rc, 1)
                self.assertIn(f"::error::fnx-ue1-dev: COMPONENT {bad!r} is not a component name", out)
                self.assertEqual(self.described, ["aws-iam-role/ci-plan"])  # COMPONENT is never described

    def test_a_required_dns_identity_makes_a_consumer(self):
        """E4f0 D3: auth.identities.<settings.dns.profile or the literal dns-primary>.required, whatever the component
        (#574 review: a dns-primary key left behind by a settings.dns.profile change still counts)."""
        role = {("aws-iam-role/dns-plan-dev", "fnx-ue1-network"): dns_role("plan", "dev")}
        for profile, identities, arn in ((None, {"dns-primary": {"required": True}}, True),
                                         ("dns-net", {"dns-net": {"required": "true"}}, True),
                                         ("dns-net", {"dns-primary": {"required": True}}, True),
                                         ("dns-net", {"dns-other": {"required": True}}, False),
                                         (None, {"dns-net": {"required": True}}, False),
                                         (None, {"dns-primary": {"required": False}}, False)):
            with self.subTest(profile=profile, identities=identities):
                probe = consumer("probe", "dev")
                probe["settings"]["dns"]["profile"] = profile
                probe["auth"] = {"identities": identities}
                rc, _, err, _ = self.run_main("fnx-ue1-dev", "probe", {("probe", "fnx-ue1-dev"): probe, **role}, "plan")
                want = f"arn:aws:iam::{NET_ID}:role/fnx-ue1-network-dns-plan-dev" if arn else ""
                self.assertEqual((rc, err), (0, f"fnx-ue1-dev: dns_arn={want}\n"))
        bad = consumer("probe", "dev")
        bad["auth"] = {"identities": {"dns-primary": {"required": "yes"}}}
        rc, out, _, _ = self.run_main("fnx-ue1-dev", "probe", {("probe", "fnx-ue1-dev"): bad}, "plan")
        self.assertEqual(rc, 1)
        self.assertIn("auth.identities.dns-primary.required is 'yes', not a boolean", out)
        # The lint scripts' pre-scan reports it cleanly too (check-domains reads it through is_dns_consumer).
        self.assertEqual(ci_apply_role_arn.flag_errors({"s": {"components": {"terraform": {"probe": bad}}}}), [
            "s: probe auth.identities.dns-primary.required is 'yes', not a boolean (true or false); "
            "Atmos/Terraform reads only true or false"])

    def test_flag_errors_reports_a_bad_auth_flag_of_any_identity(self):
        """AUTH_FLAGS are scanned on every auth.identities entry (not as vars), with a located error per instance."""
        self.assertEqual(ci_apply_role_arn.AUTH_FLAGS, ("required",))
        self.assertNotIn("required", ci_apply_role_arn.BOOLEAN_VARS)
        for key, value in (("dns-primary", "True"), ("ci", 1), ("fnx-dev/AdministratorAccess", "yes")):
            with self.subTest(key=key, value=value):
                bad = {"vars": {}, "auth": {"identities": {"ok": {"required": "false"}, key: {"required": value}}}}
                self.assertEqual(ci_apply_role_arn.flag_errors({"s": {"components": {"terraform": {"probe": bad}}}}), [
                    f"s: probe auth.identities.{key}.required is {value!r}, not a boolean (true or false); "
                    "Atmos/Terraform reads only true or false"])
        good = {"auth": {"identities": {"dns-primary": {"required": True}, "ci": {"kind": "aws/assume-role"}, "x": None}}}
        self.assertEqual(ci_apply_role_arn.flag_errors({"s": {"components": {"terraform": {"probe": good}}}}), [])
        # A var named required is not a boolean the lint reads: flag_errors leaves it alone.
        self.assertEqual(ci_apply_role_arn.flag_errors({"s": {"components": {"terraform": {"p": {"vars": {"required": "yes"}}}}}}), [])


class StackDnsArnTest(unittest.TestCase):
    """E4f6b: --stack-dns, the dns_arn of a whole stack's DNS consumers (drift and CD plan or deploy whole stacks)."""

    def run_main(self, stack, components, roles, kind, component="", stack_dns=True, listed=True):
        """main() with `atmos describe stacks` listing {name: instance} and describe component serving `roles`
        ({(instance, stack): instance}): (rc, stdout, stderr, $GITHUB_OUTPUT)."""
        stage = stack.split("-")[2]
        instances = {(f"aws-iam-role/ci-{kind}", stack): ci(kind=kind, stage=stage, environment=stack.split("-")[1],
                                                             account=STAGE_IDS.get(stage, "555555555555")),
                     **{(name, stack): instance for name, instance in components.items()}, **roles}
        self.described = []

        def describe(cmd):
            if cmd[2] == "stacks":
                self.described.append(("stacks", cmd[4], cmd[6]))
                if not listed:
                    raise subprocess.CalledProcessError(1, cmd)
                return json.dumps({stack: {"components": {"terraform": components}}} if cmd[4] == stack else {})
            self.described.append(cmd[3])
            if (cmd[3], cmd[5]) not in instances:
                raise subprocess.CalledProcessError(1, cmd)
            return json.dumps(instances[(cmd[3], cmd[5])])

        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp, "out")
            argv = ["ci-apply-role-arn.py", "--kind", kind, *(["--stack-dns"] if stack_dns else [])]
            with mock.patch.dict(os.environ, {"STACK": stack, "GITHUB_OUTPUT": str(path), "COMPONENT": component}), \
                    mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(ci_apply_role_arn.subprocess, "check_output", describe), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = ci_apply_role_arn.main()
            return rc, out.getvalue(), err.getvalue(), path.read_text() if path.exists() else ""

    def test_a_stack_with_a_consumer_gets_its_stages_role_of_each_kind(self):
        for stage in STAGE_IDS:
            for kind in ci_apply_role_arn.KINDS:
                with self.subTest(stage=stage, kind=kind):
                    stack, other = f"fnx-ue1-{stage}", "apply" if kind == "plan" else "plan"
                    rc, out, err, output = self.run_main(stack, {
                        "aws-dns-delegated": consumer("aws-dns-delegated", stage),
                        "network/main": consumer("dns", stage, dns_account_profile_name="dns-primary"),
                        "eks/main": consumer("eks", stage)}, {
                        (f"aws-iam-role/dns-{kind}-{stage}", "fnx-ue1-network"): dns_role(kind, stage),
                        (f"aws-iam-role/dns-{other}-{stage}", "fnx-ue1-network"): dns_role(other, stage, enabled=False)}, kind)
                    arn = f"arn:aws:iam::{NET_ID}:role/fnx-ue1-network-dns-{kind}-{stage}"
                    self.assertEqual(rc, 0, out)
                    # stdout stays the one CI ARN line (scripts/check-stack-samples.sh), byte-identical to the COMPONENT mode.
                    self.assertEqual(out, f"{stack}: arn:aws:iam::{STAGE_IDS[stage]}:role/{stack}-ci-{kind}\n")
                    self.assertEqual(err, f"{stack}: dns_arn={arn}\n")
                    self.assertTrue(output.endswith(f"\ndns_arn={arn}\n"), output)
                    # The stack is listed once, the role described once: the other kind's role is never read.
                    self.assertEqual(self.described, [f"aws-iam-role/ci-{kind}", ("stacks", stack, "component,metadata,settings,vars,auth"),
                                                      f"aws-iam-role/dns-{kind}-{stage}"])

    def test_a_stack_without_an_enabled_consumer_gets_none(self):
        for stack, components in (
                ("fnx-ue1-dev", {}),
                ("fnx-ue1-dev", {"eks/main": consumer("eks", "dev"), "network/main": consumer("dns", "dev")}),
                ("fnx-ue1-dev", {"aws-dns-delegated": consumer("aws-dns-delegated", "dev", metadata={"enabled": "false"}),
                                 "abstract": consumer("aws-dns-delegated", "dev", metadata={"type": "abstract"})}),
                ("fnx-ue1-dev-alice", {"network/main": consumer("dns", "dev")}),
                ("fnx-ew1-prod", {"network/main": consumer("dns", "prod")})):
            for kind in ci_apply_role_arn.KINDS:
                with self.subTest(stack=stack, components=sorted(components), kind=kind):
                    rc, out, err, output = self.run_main(stack, components, {}, kind)
                    self.assertEqual((rc, err), (0, f"{stack}: dns_arn=\n"), out)
                    self.assertTrue(output.endswith("\ndns_arn=\n"), output)

    def test_a_missing_or_disabled_role_fails_early_naming_every_consumer(self):
        components = {"aws-dns-delegated": consumer("aws-dns-delegated", "prod"),
                      "network/main": consumer("dns", "prod", dns_account_profile_name="dns-primary")}
        for case, role in (("disabled", dns_role("plan", "prod", enabled=False)), ("missing", None)):
            with self.subTest(case):
                roles = {("aws-iam-role/dns-plan-prod", "fnx-ue1-network"): role} if role else {}
                rc, out, err, output = self.run_main("fnx-ue1-prod", components, roles, "plan")
                self.assertEqual((rc, err, output), (1, "", ""))
                self.assertEqual(out, "::error::fnx-ue1-prod: aws-dns-delegated, network/main need aws-iam-role/dns-plan-prod in "
                                      "fnx-ue1-network (enabled; settings.dns.stack), which is missing or disabled. Enable that "
                                      "instance (catalog/aws-iam-role/dns-delegation) before the consumer\n")

    def test_consumers_naming_different_roles_fail(self):
        odd = consumer("aws-dns-delegated", "prod")
        odd["settings"]["context"]["stage"] = "staging"
        rc, out, _, output = self.run_main("fnx-ue1-prod", {"aws-dns-delegated": consumer("aws-dns-delegated", "prod"), "odd": odd},
                                           {}, "apply")
        self.assertEqual((rc, output), (1, ""))
        self.assertIn("::error::fnx-ue1-prod: its DNS consumers need different DNS roles (aws-dns-delegated -> "
                      "aws-iam-role/dns-apply-prod in fnx-ue1-network; odd -> aws-iam-role/dns-apply-staging in fnx-ue1-network)", out)

    def test_an_unlisted_or_unknown_stack_fails(self):
        rc, out, _, _ = self.run_main("fnx-ue1-dev", {}, {}, "plan", listed=False)
        self.assertEqual((rc, out), (1, "::error::fnx-ue1-dev: cannot list the stack's instances (atmos describe stacks failed)\n"))
        with mock.patch.object(ci_apply_role_arn, "describe", return_value=ci(kind="plan", stage="dev")), \
                mock.patch.object(ci_apply_role_arn.subprocess, "check_output", return_value="{}"), \
                mock.patch.dict(os.environ, {"STACK": "fnx-ue1-nope", "COMPONENT": ""}), \
                mock.patch.object(sys, "argv", ["ci-apply-role-arn.py", "--kind", "plan", "--stack-dns"]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(ci_apply_role_arn.main(), 1)
        self.assertEqual(out.getvalue(), "::error::fnx-ue1-nope: is not a stack Atmos knows\n")

    def test_without_the_flag_or_with_a_component_the_stack_is_never_listed(self):
        """The #574 COMPONENT mode is unchanged: --stack-dns applies only when COMPONENT is empty."""
        components = {"aws-dns-delegated": consumer("aws-dns-delegated", "dev"), "eks/main": consumer("eks", "dev")}
        role = {("aws-iam-role/dns-plan-dev", "fnx-ue1-network"): dns_role("plan", "dev")}
        rc, _, err, _ = self.run_main("fnx-ue1-dev", components, role, "plan", stack_dns=False)
        self.assertEqual((rc, err, self.described), (0, "fnx-ue1-dev: dns_arn=\n", ["aws-iam-role/ci-plan"]))
        rc, _, err, _ = self.run_main("fnx-ue1-dev", components, role, "plan", component="eks/main")
        self.assertEqual((rc, err, self.described), (0, "fnx-ue1-dev: dns_arn=\n", ["aws-iam-role/ci-plan", "eks/main"]))
        rc, _, err, _ = self.run_main("fnx-ue1-dev", components, role, "plan", component="aws-dns-delegated")
        self.assertEqual((rc, err), (0, f"fnx-ue1-dev: dns_arn=arn:aws:iam::{NET_ID}:role/fnx-ue1-network-dns-plan-dev\n"))
        self.assertNotIn("stacks", [d[0] for d in self.described if isinstance(d, tuple)])


if __name__ == "__main__":
    unittest.main()
