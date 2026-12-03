"""Tests for scripts/check-vendor.py: python3 -m unittest workflows/scripts/common/test_check_vendor.py

The CLI cases read YAML through yq, as the script does (the lint workflow installs it).
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import shutil
import tempfile
import unittest
from unittest import mock

_spec = importlib.util.spec_from_file_location(
    "check_vendor", pathlib.Path(__file__).resolve().parents[3] / "scripts" / "check-vendor.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

TARGET = "components/terraform/access-analyzer"
MAIN_TF = 'resource "aws_accessanalyzer_analyzer" "default" {}\n'
DIGEST = hashlib.sha256(MAIN_TF.encode()).hexdigest()


def source(**over):
    return {"component": "access-analyzer", "version": "v2.0.1", "targets": [TARGET],
            "source": "github.com/cloudposse-terraform-components/aws-access-analyzer.git//src?ref={{ .Version }}",
            **over}


def manifest(*srcs):
    return {"apiVersion": "atmos/v1", "kind": "AtmosVendorConfig", "spec": {"sources": list(srcs)}}


def mixin(**over):
    return {"component": "access-analyzer-mixins", "version": "v0.5.0", "targets": [TARGET],
            "source": "github.com/cloudposse-terraform-components/mixins.git//src/mixins?ref={{ .Version }}",
            "included_paths": ["providers-account-map-bypass.depth-1.tf"], **over}


MIXIN_TF = 'provider "aws" {}\n'


def mixin_lock(path="providers-account-map-bypass.depth-1.tf"):
    both = lock()
    both["artifacts"]["mix"] = {"name": "access-analyzer-mixins", "target": TARGET, "files": [
        {"path": path, "type": "file", "sha256": hashlib.sha256(MIXIN_TF.encode()).hexdigest()}]}
    return both


def lock(digest=DIGEST):
    return {"version": 1, "artifacts": {"id": {"name": "access-analyzer", "target": TARGET,
                                               "files": [{"path": "main.tf", "type": "file", "sha256": digest}]}}}


class Fixture(unittest.TestCase):
    """A temp root holding the vendored main.tf; write() adds files under it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.write(f"{TARGET}/main.tf", MAIN_TF)
        # The repository's entries name real targets this fixture lacks; a test lists its own.
        for name in ("TFLINT_ALLOWLIST", "HOUSE_FILE_ALLOWLIST", "BYPASSED_READS"):
            patcher = mock.patch.object(check, name, ())
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)


class ManifestTest(unittest.TestCase):
    def test_valid(self):
        other = source(component="b", version="2.0.1", targets=["components/terraform/b"])
        catalog = source(component="c", targets=["stacks/catalog/c/catalog"],
                         source="github.com/cloudposse-terraform-components/aws-c.git//catalog?ref={{ .Version }}")
        self.assertEqual(check.check_manifest(manifest(source(), other, catalog)), [])

    def test_one_finding_each(self):
        with_imports = manifest(source())
        with_imports["spec"]["imports"] = ["vendor/security"]
        for label, m in {
            "branch": manifest(source(version="main")),
            "hardcoded ref": manifest(source(source="github.com/cloudposse-terraform-components/aws-x.git?ref=v2.0.1")),
            "other org": manifest(source(source="github.com/example/aws-x.git?ref={{ .Version }}")),
            "two targets": manifest(source(targets=[TARGET, "components/terraform/x"])),
            "nested target": manifest(source(targets=["components/terraform/vendor/x"])),
            "stack manifest target": manifest(source(targets=["stacks/orgs/x/catalog"])),
            "catalog not named catalog": manifest(source(targets=["stacks/catalog/x"])),
            "imports": with_imports,
        }.items():
            with self.subTest(label):
                self.assertEqual(len(check.check_manifest(m)), 1)
        self.assertEqual(len(check.check_manifest(manifest(source(), source()))), 2)

    def test_mixins(self):
        good = mixin()
        self.assertEqual(check.check_manifest(manifest(source(), good)), [])
        for label, m in {
            "no owning source": manifest(good),
            "wrong name": manifest(source(), mixin(component="x-mixins")),
            "other target": manifest(source(), mixin(targets=["components/terraform/x"])),
            "glob": manifest(source(), mixin(included_paths=["*.tf"])),
            "no files": manifest(source(), mixin(included_paths=[])),
            "other path": manifest(source(), mixin(
                source="github.com/cloudposse-terraform-components/mixins.git//src?ref={{ .Version }}")),
        }.items():
            with self.subTest(label):
                self.assertTrue(check.check_manifest(m), label)

    def test_component_own_mixin(self):
        """A component repository's mixins/ (aws-dns-delegated//mixins), vendored beside its src (E4f5a)."""
        own = lambda **over: {
            "component": "access-analyzer-dns-mixin", "version": "v2.0.1", "targets": [TARGET],
            "source": "github.com/cloudposse-terraform-components/aws-access-analyzer.git//mixins?ref={{ .Version }}",
            "included_paths": ["providers-dns-primary.tf"], **over}
        self.assertEqual(check.check_manifest(manifest(source(), own())), [])
        self.assertEqual(check.check_manifest(manifest(source(), mixin(), own())), [])
        other_repo = "github.com/cloudposse-terraform-components/aws-x.git//mixins?ref={{ .Version }}"
        for label, m in {
            "no owning source": manifest(own()),
            "other repository": manifest(source(), own(source=other_repo)),
            "other version": manifest(source(), own(version="v2.0.2")),
            "named -mixins": manifest(source(), own(component="access-analyzer-mixins")),
            "other name": manifest(source(), own(component="x-dns-mixin")),
            "other target": manifest(source(), own(targets=["components/terraform/x"])),
            "two targets": manifest(source(), own(targets=[TARGET, TARGET])),
            "glob": manifest(source(), own(included_paths=["*.tf"])),
            "no files": manifest(source(), own(included_paths=[])),
        }.items():
            with self.subTest(label):
                self.assertTrue(check.check_manifest(m), label)


class LockTest(Fixture):
    def errs(self, lck=None):
        return check.check_lock(manifest(source()), lock() if lck is None else lck, self.root)

    def test_house_and_generated_files_pass(self):
        for rel in (".terraform.lock.hcl", "main_override.tf", ".terraform/modules/modules.json", "backend.tf.json"):
            self.write(f"{TARGET}/{rel}", "{}")
        self.assertEqual(self.errs(), [])

    def test_house_terraform_tests_only_in_top_level_tests(self):
        self.write(f"{TARGET}/tests/override.tftest.hcl", "")
        self.assertEqual(self.errs(), [])
        for rel in ("tests/override.tftest.hcl.bak", "tests/helper.tf", "tests/sub/deep.tftest.hcl",
                    "other/x.tftest.hcl", "top.tftest.hcl"):
            self.write(f"{TARGET}/{rel}", "")
            errs = self.errs()
            self.assertIn(f"{rel}: not from the vendor pull", errs[0], rel)
            # A directory holding no kept file (tests/sub, other) is its own finding.
            self.assertEqual(len(errs), 1 if os.path.dirname(rel) in ("", "tests") else 2, (rel, errs))
            os.remove(os.path.join(self.root, TARGET, rel))
            if os.path.dirname(rel) not in ("", "tests"):
                os.rmdir(os.path.join(self.root, TARGET, os.path.dirname(rel)))

    HOUSE = 'plugin "terraform" {\n  enabled = true\n}\n'
    TAIL = ('\n# Cloud Posse remote-state.tf uses lookup() with 2 arguments.\n'
            'rule "terraform_deprecated_lookup" {\n  enabled = false\n}\n')
    LISTED = ((TARGET, "terraform_deprecated_lookup", "lookup() with 2 arguments"),)

    def tflint(self, text, allowlist=LISTED):
        self.write(check.TFLINT, self.HOUSE)
        self.write(f"{TARGET}/{check.TFLINT}", text)
        return check.check_lock(manifest(source()), lock(), self.root, allowlist)

    def test_house_tflint_config_only_disables_rules(self):
        house, tail = self.HOUSE, self.TAIL
        self.assertEqual(self.tflint(house + tail), [])
        for bad in (house.replace("true", "false") + tail,  # the house config changed
                    house + tail.replace("false", "true"),  # a rule switched on
                    house + tail.replace("# Cloud Posse remote-state.tf uses lookup() with 2 arguments.\n", "")):
            with self.subTest(bad=bad):
                errs = self.tflint(bad)
                # The bad file disables nothing, so the entry is also stale.
                self.assertEqual(len(errs), 2, errs)
                self.assertIn("verbatim", errs[0])
        os.remove(os.path.join(self.root, TARGET, check.TFLINT))
        self.write(f"{TARGET}/modules/{check.TFLINT}", house + tail)
        self.assertIn("not from the vendor pull", self.errs()[0])

    def test_tflint_rule_must_be_listed_for_its_target(self):
        other = ((TARGET, "terraform_unused_declarations", "x"),
                 ("components/terraform/other", "terraform_deprecated_lookup", "x"))
        for allowlist in ((), other):
            with self.subTest(allowlist=allowlist):
                errs = [e for e in self.tflint(self.HOUSE + self.TAIL, allowlist) if "stale" not in e]
                self.assertEqual(len(errs), 1, errs)
                self.assertIn("disables terraform_deprecated_lookup, which TFLINT_ALLOWLIST does not list", errs[0])

    def test_tflint_entry_needs_a_reason(self):
        for why in ("", "  ", None):
            with self.subTest(why=why):
                errs = self.tflint(self.HOUSE + self.TAIL, ((TARGET, "terraform_deprecated_lookup", why),))
                self.assertEqual(len(errs), 1, errs)
                self.assertIn("allowlist entry terraform_deprecated_lookup has no reason", errs[0])

    def test_stale_tflint_entry_fails(self):
        # The listed rule is no longer disabled, or the target has no .tflint.hcl at all.
        errs = self.tflint(self.HOUSE)
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("allowlist entry terraform_deprecated_lookup", errs[0])
        self.assertIn("stale", errs[0])
        os.remove(os.path.join(self.root, TARGET, check.TFLINT))
        errs = check.check_lock(manifest(source()), lock(), self.root, self.LISTED)
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("stale", errs[0])

    HOUSE_LISTED = ((TARGET, "detector_house.tf", "a lookup an override cannot add"),)

    def house(self, allowlist, lck=None):
        return check.check_lock(manifest(source()), lock() if lck is None else lck, self.root, (), allowlist)

    def test_listed_house_file_passes(self):
        self.write(f"{TARGET}/detector_house.tf", "")
        self.assertEqual(self.house(self.HOUSE_LISTED), [])

    def test_unlisted_house_file_fails(self):
        # Not listed at all, or listed for another target only.
        self.write(f"{TARGET}/detector_house.tf", "")
        other = (("components/terraform/other", "detector_house.tf", "x"),)
        for allowlist in ((), other):
            with self.subTest(allowlist=allowlist):
                errs = [e for e in self.house(allowlist) if "stale" not in e]
                self.assertEqual(len(errs), 1, errs)
                self.assertIn("detector_house.tf: not from the vendor pull", errs[0])

    def test_house_entry_needs_a_reason(self):
        self.write(f"{TARGET}/detector_house.tf", "")
        for why in ("", "  ", None):
            with self.subTest(why=why):
                errs = self.house(((TARGET, "detector_house.tf", why),))
                self.assertEqual(len(errs), 1, errs)
                self.assertIn("HOUSE_FILE_ALLOWLIST entry has no reason", errs[0])

    def test_missing_house_file_is_stale(self):
        errs = self.house(self.HOUSE_LISTED)
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("names no file there (stale; drop it)", errs[0])

    def test_house_file_the_pull_ships_fails(self):
        self.write(f"{TARGET}/detector_house.tf", MAIN_TF)
        lck = lock()
        lck["artifacts"]["id"]["files"].append({"path": "detector_house.tf", "type": "file", "sha256": DIGEST})
        errs = self.house(self.HOUSE_LISTED, lck)
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("rename the house file", errs[0])

    def test_house_entry_must_be_named_house_tf(self):
        self.write(f"{TARGET}/detector.tf", "")
        errs = self.house(((TARGET, "detector.tf", "a lookup"),))
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("must be named *_house.tf", errs[0])

    def test_house_files_reject_state_and_provider_blocks(self):
        # moved/removed/import in any house .tf (allowlisted or override); provider in an
        # allowlisted house file only (an override may replace the provider).
        for rel, text in (("detector_house.tf", 'moved {\n  from = a.b\n  to   = a.c\n}\n'),
                          ("detector_house.tf", 'removed {\n  from = a.b\n}\n'),
                          ("detector_house.tf", 'import {\n  to = a.b\n  id = "x"\n}\n'),
                          ("detector_house.tf", 'provider "aws" {\n  region = "us-east-1"\n}\n'),
                          ("main_override.tf", 'import {\n  to = a.b\n  id = "x"\n}\n')):
            with self.subTest(rel=rel, text=text):
                self.write(f"{TARGET}/{rel}", text)
                errs = [e for e in self.house(self.HOUSE_LISTED) if "stale" not in e]
                self.assertEqual(len(errs), 1, errs)
                self.assertIn(f"{rel}: a {text.split()[0]} block", errs[0])
                os.remove(os.path.join(self.root, TARGET, rel))
        self.write(f"{TARGET}/detector_house.tf", 'data "aws_guardduty_detector" "this" {}\n')
        self.write(f"{TARGET}/providers_override.tf", 'provider "aws" {\n  alias = "x"\n}\n')
        self.assertEqual(self.house(self.HOUSE_LISTED), [])

    BYPASSED = ((TARGET, "remote-state_override.tf", "detector", "no live read"),)
    OVERRIDE = 'module "detector" {\n  count  = 1\n  bypass = BYPASS\n  defaults = {\n    id = "x"\n  }\n}\n'

    def bypass(self):
        return check.check_lock(manifest(source()), lock(), self.root, (), (), self.BYPASSED)

    def test_bypassed_read_passes(self):
        self.write(f"{TARGET}/remote-state_override.tf", self.OVERRIDE.replace("BYPASS", "true"))
        self.assertEqual(self.bypass(), [])

    def test_live_read_fails(self):
        # bypass false, bypass only in another module's block, or no bypass at all.
        other = 'module "detector" {\n  count = 1\n}\n\nmodule "other" {\n  bypass = true\n}\n'
        for text in (self.OVERRIDE.replace("BYPASS", "false"), other, 'module "detector" {\n}\n'):
            with self.subTest(text=text):
                self.write(f"{TARGET}/remote-state_override.tf", text)
                errs = self.bypass()
                self.assertEqual(len(errs), 1, errs)
                self.assertIn("must set `bypass = true`", errs[0])

    def test_another_override_undoing_the_bypass_fails(self):
        # Overrides merge (z_ after remote-state_): a later bypass = false or a variable wins.
        self.write(f"{TARGET}/remote-state_override.tf", self.OVERRIDE.replace("BYPASS", "true"))
        for value in ("false", "var.bypass"):
            with self.subTest(value=value):
                self.write(f"{TARGET}/z_override.tf", self.OVERRIDE.replace("BYPASS", value))
                errs = self.bypass()
                self.assertEqual(len(errs), 1, errs)
                self.assertIn("z_override.tf: module detector sets bypass to other than true", errs[0])
        # An unformatted header (extra spaces, no space before the brace) is still that module's block.
        for header in ('module  "detector"{', 'module "detector"   {  '):
            with self.subTest(header=header):
                self.write(f"{TARGET}/z_override.tf", f"{header}\n  bypass = false\n}}\n")
                errs = self.bypass()
                self.assertEqual(len(errs), 1, errs)
                self.assertIn("z_override.tf: module detector sets bypass to other than true", errs[0])
        self.write(f"{TARGET}/z_override.tf", 'module "detector" {\n  count = 0\n}\n')
        self.assertEqual(self.bypass(), [])

    def test_missing_bypass_override_fails(self):
        errs = self.bypass()
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("missing; it must bypass module detector", errs[0])

    def test_edited_missing_extra(self):
        self.write(f"{TARGET}/main.tf", MAIN_TF + "# local edit\n")
        self.assertIn("edited in place", self.errs()[0])
        os.remove(os.path.join(self.root, TARGET, "main.tf"))
        self.write(f"{TARGET}/extra.tf", "")
        errs = self.errs()
        self.assertEqual(len(errs), 2)
        self.assertIn("missing on disk", errs[0])
        self.assertIn("not from the vendor pull", errs[1])

    def test_mixin_receipt_shares_the_target(self):
        m = manifest(source(), mixin())
        self.write(f"{TARGET}/providers-account-map-bypass.depth-1.tf", MIXIN_TF)
        self.assertEqual(check.check_lock(m, mixin_lock(), self.root), [])
        # Without the mixin's receipt its file is an extra and the source has no receipt.
        errs = check.check_lock(m, lock(), self.root)
        self.assertEqual(sum("no receipt" in e for e in errs), 1, errs)
        self.assertEqual(sum("not from the vendor pull" in e for e in errs), 1, errs)
        # Two sources writing one file.
        self.write(f"{TARGET}/main.tf", MIXIN_TF)
        errs = check.check_lock(m, mixin_lock("main.tf"), self.root)
        self.assertIn("written by two vendor sources", errs[0])

    def test_receipt_gaps(self):
        self.assertIn("no receipt", self.errs({})[0])
        orphan = lock()
        orphan["artifacts"]["old"] = {"target": "components/terraform/old", "files": []}
        self.assertIn("does not declare", self.errs(orphan)[0])

    def test_symlinks_and_empty_dirs(self):
        outside = os.path.join(self.root, "outside")
        os.makedirs(outside)
        os.symlink(outside, os.path.join(self.root, TARGET, "linked-dir"))
        os.symlink("main.tf", os.path.join(self.root, TARGET, "alias.tf"))
        os.makedirs(os.path.join(self.root, TARGET, "empty"))
        errs = self.errs()
        self.assertEqual(sum("a symlink" in e for e in errs), 2, errs)
        self.assertEqual(sum("no vendored or house file" in e for e in errs), 1, errs)
        self.assertEqual(len(errs), 3, errs)

    def test_symlinked_receipt_file(self):
        os.rename(os.path.join(self.root, TARGET, "main.tf"), os.path.join(self.root, "real.tf"))
        os.symlink(os.path.join(self.root, "real.tf"), os.path.join(self.root, TARGET, "main.tf"))
        errs = self.errs()
        self.assertIn("not a regular file", errs[0])
        self.assertIn("a symlink", errs[1])

    def test_unsafe_and_non_file_receipt_entries(self):
        for path in ("../../../etc/passwd", "/etc/passwd", "a/../main.tf", "./main.tf", ""):
            with self.subTest(path):
                bad = lock()
                bad["artifacts"]["id"]["files"].append({"path": path, "type": "file", "sha256": DIGEST})
                self.assertEqual([e for e in self.errs(bad) if "unsafe path" in e], [e for e in self.errs(bad)])
        bad = lock()
        bad["artifacts"]["id"]["files"].append({"path": "link.tf", "type": "symlink"})
        self.assertIn("vendored dirs hold regular files only", self.errs(bad)[0])


class CliTest(Fixture):
    def run_main(self, *args):
        cwd, out = os.getcwd(), io.StringIO()
        try:
            os.chdir(self.root)
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = check.main(["check-vendor.py", *args])
        finally:
            os.chdir(cwd)
        return code, out.getvalue()

    def vendor(self, digest=DIGEST):
        # JSON is YAML: yq reads these as the real files.
        self.write("vendor.yaml", json.dumps(manifest(source())))
        self.write("vendor.lock.yaml", json.dumps(lock(digest)))

    def test_no_manifest_passes(self):
        self.assertEqual(self.run_main(), (0, "check-vendor: no vendor.yaml, nothing is vendored\n"))
        self.assertEqual(self.run_main("--list"), (0, ""))
        self.assertEqual(self.run_main("--repull")[0], 0)

    def test_clean_list_and_wrong_sha(self):
        self.vendor()
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual(self.run_main("--list"), (0, f"{TARGET}\n"))
        self.vendor("0" * 64)
        code, out = self.run_main()
        self.assertEqual((code, "edited in place" in out), (1, True))

    def test_bad_usage_exits_2(self):
        self.assertEqual([self.run_main(*a)[0] for a in (("--list", "--repull"), ("--nope",))], [2, 2])

    def test_list_with_bad_manifest_exits_2(self):
        self.write("vendor.yaml", json.dumps(manifest(source(targets=["../../etc"]))))
        self.assertEqual(self.run_main("--list"), (2, ""))

    def repull(self, fresh_lock):
        """--repull with a fake atmos (outside the repo) that writes fresh_lock into its working directory."""
        fake = tempfile.mkdtemp(prefix="fake-atmos-")
        self.addCleanup(shutil.rmtree, fake, True)
        with open(os.path.join(fake, "atmos"), "w") as fh:
            fh.write('#!/bin/sh\nprintf "%s" "$FAKE_LOCK" > vendor.lock.yaml\n')
        os.chmod(os.path.join(fake, "atmos"), 0o755)
        env = {"PATH": fake + os.pathsep + os.environ["PATH"], "FAKE_LOCK": json.dumps(fresh_lock)}
        with mock.patch.dict(os.environ, env):
            return self.run_main("--repull")

    def test_repull_match(self):
        self.vendor()
        self.assertEqual(self.repull(lock())[0], 0)

    def test_repull_mismatches(self):
        self.vendor()
        code, out = self.repull({"version": 1, "artifacts": {}})
        self.assertEqual((code, "in the committed vendor.lock.yaml only" in out), (1, True), out)
        code, out = self.repull(lock("1" * 64))
        self.assertEqual((code, "differs from a fresh pull" in out), (1, True), out)
        # The pull runs in the scratch dir: run in the repo, it would overwrite the committed lock.
        with open(os.path.join(self.root, "vendor.lock.yaml")) as fh:
            self.assertEqual(json.load(fh), lock())


if __name__ == "__main__":
    unittest.main()
