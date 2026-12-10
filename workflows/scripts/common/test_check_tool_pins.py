"""Tests for scripts/check-tool-pins.py (stdlib only): python3 -m unittest workflows/scripts/common/test_check_tool_pins.py"""

import contextlib
import importlib.util
import io
import json
import os
import pathlib
import tempfile
import textwrap
import unittest
from unittest import mock

_spec = importlib.util.spec_from_file_location(
    "check_tool_pins",
    pathlib.Path(__file__).resolve().parents[3] / "scripts" / "check-tool-pins.py",
)
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

WORKFLOW = """\
workflows:
  lint:
    dependencies:
      tools:
        hashicorp/terraform: "1.16.3"
        tflint: "v0.64.0"
        wasilibs/go-yamllint: "1.38.0"
    steps:
      - command: terraform fmt
"""


class CheckToolPinsTest(unittest.TestCase):
    def run_check(self, files, describe=None, atmos_on_path=False, stacks=None, config=None, stderr="", ci=False):
        """Run main() on `files`. `describe` is the `atmos describe workflows` JSON Atmos would
        return (default: exactly what the line scan reads, so only the line scan is exercised);
        `stacks`/`config` are `atmos describe stacks`/`config` JSON (default: no pins), `stderr` its
        warnings; atmos_on_path=True uses neither them nor the env seam; ci=True sets GITHUB_ACTIONS."""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            for name, text in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(textwrap.dedent(text))
            if describe is None:
                describe = {}
                for path in sorted(root.glob("workflows/*.yaml")):
                    read = {}
                    with contextlib.suppress(check.PinError):  # the check reports it itself
                        for _ in check.declarations(path.read_text().splitlines(), read):
                            pass
                    describe[path.name] = {"workflows": {
                        wf: {"dependencies": {"tools": {t: v for t, (v, _) in pins.items()}}} for wf, pins in read.items()
                    }}
            seam = root / "describe.json"
            seam.write_text(json.dumps({"workflows": describe, "stacks": stacks or {}, "config": config or {}, "stderr": stderr}))
            env = {} if atmos_on_path else {check.DESCRIBE_ENV: str(seam)}
            err = io.StringIO()
            with mock.patch.dict(os.environ, env), mock.patch.object(check.shutil, "which", return_value=None):
                os.environ.pop("GITHUB_ACTIONS", None)  # CI runs these tests; patch.dict restores it
                if ci:
                    os.environ["GITHUB_ACTIONS"] = "true"
                with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    rc = check.main(["check-tool-pins.py", str(root)])
            return rc, err.getvalue()

    def test_agreeing_pins_pass(self):
        rc, err = self.run_check({
            "workflows/lint.yaml": WORKFLOW,
            "stacks/orgs/x/_defaults.yaml": 'terraform:\n  dependencies:\n    tools:\n      terraform: "1.16.3"\n',
            ".github/workflows/ci.yml": "run: atmos toolchain install terraform@1.16.3 tflint@0.64.0\n",
            ".pre-commit-config.yaml": "additional_dependencies: ['yamllint==1.38.0']\n",
            "README.md": "Atmos installs Terraform 1.16.3.\n",
        })
        self.assertEqual((rc, err), (0, ""))

    def test_mismatch_in_a_second_workflow_fails(self):
        rc, err = self.run_check({
            "workflows/lint.yaml": WORKFLOW,
            "workflows/validate.yaml": WORKFLOW.replace('"1.16.3"', '"1.16.4"'),
        })
        self.assertEqual(rc, 1)
        self.assertIn("terraform is pinned to 2 versions", err)
        self.assertIn("1.16.3: workflows/lint.yaml:5", err)
        self.assertIn("1.16.4: workflows/validate.yaml:5", err)

    def test_stale_copy_in_any_mention_form_fails(self):
        for name, text in {
            ".github/workflows/ci.yml": "run: atmos toolchain install terraform@1.16.2\n",
            "README.md": "Atmos installs Terraform 1.16.2.\n",
            ".pre-commit-config.yaml": "additional_dependencies: ['yamllint==1.37.0']\n",
            "atmos.yaml": "# tflint v0.63.0 is the old pin\n",
            "Makefile": "TFLINT=tflint@0.63.0\n",
            "workflows/x.yaml": "env:\n  TF_VERSION: 1.16.2\n",
            "workflows/scripts/common/run.sh": "TERRAFORM_VERSION=1.16.2\n",
            "docs/x.md": "terraform_version: '1.16.2'\n",
            "scripts/get.sh": "curl -O .../terraform-1.16.2.zip\n",
        }.items():
            with self.subTest(name=name):
                rc, err = self.run_check({"workflows/lint.yaml": WORKFLOW, name: text})
                self.assertEqual(rc, 1, err)
                self.assertIn(f"{name}:", err)

    def test_single_quoted_and_flow_style_declarations_are_read(self):
        deps = "workflows:\n  v:\n    dependencies:\n      "
        for tools in ("tools:\n        terraform: '1.16.2'", "tools: {terraform: \"1.16.2\", 'jqlang/jq': '1.8.2'}"):
            with self.subTest(tools=tools):
                rc, err = self.run_check({"workflows/lint.yaml": WORKFLOW, "workflows/v.yaml": deps + tools + "\n"})
                self.assertEqual(rc, 1)
                self.assertIn("1.16.2: workflows/v.yaml:", err)
        quoted = WORKFLOW.replace('"v0.64.0"', "'v0.63.0'")
        rc, err = self.run_check({"workflows/lint.yaml": quoted, "workflows/v.yaml": WORKFLOW})
        self.assertIn("tflint is pinned to 2 versions", err)

    def test_unreadable_tools_entries_fail(self):
        for tools in ("tools: {terraform: latest}", "tools:\n        terraform: \"~> 1.16\"", "tools: [terraform]"):
            with self.subTest(tools=tools):
                text = f"workflows:\n  v:\n    dependencies:\n      {tools}\n"
                rc, err = self.run_check({"workflows/lint.yaml": WORKFLOW, "workflows/v.yaml": text})
                self.assertEqual(rc, 1)
                self.assertIn("workflows/v.yaml:", err)

    def test_command_dependencies_in_atmos_yaml_are_declarations(self):
        atmos = 'commands:\n  - name: sweep\n    dependencies:\n      tools:\n        mikefarah/yq: "v4.53.6"\n'
        rc, err = self.run_check({"atmos.yaml": atmos, "workflows/lint.yaml": WORKFLOW + '        # yq "4.53.5"\n'})
        self.assertEqual(rc, 1)
        self.assertIn("yq is pinned to 2 versions", err)

    def test_undeclared_and_prefixed_names_are_not_mentions(self):
        text = "Atmos 1.229.0, Python 3.13.1\nATMOS_TF_VERSION=1.0.0\nterraform-provider-aws 6.0.0\ntflint-ruleset-aws 0.40.0\n"
        rc, err = self.run_check({"workflows/lint.yaml": WORKFLOW, "Makefile": text})
        self.assertEqual((rc, err), (0, ""))

    def test_anchored_dependencies_block_is_read_and_alias_is_ignored(self):
        anchored = WORKFLOW.replace("dependencies:", "dependencies: &deps  # shared", 1)
        aliased = "workflows:\n  other:\n    dependencies: *deps\n    steps: []\n"
        files = {"workflows/lint.yaml": anchored + aliased, ".pre-commit-config.yaml": "additional_dependencies: ['yamllint==1.38.1']\n"}
        rc, err = self.run_check(files)
        self.assertEqual(rc, 1)
        self.assertIn("go-yamllint is pinned to 2 versions", err)
        files[".pre-commit-config.yaml"] = "additional_dependencies: ['yamllint==1.38.0']\n"
        self.assertEqual(self.run_check(files), (0, ""))

    def test_alias_without_a_dependencies_anchor_fails(self):
        for name, text in {
            "top-level anchor": "x-pins: &pins\n  tools:\n    terraform: \"1.16.3\"\nworkflows:\n  lint:\n    dependencies: *pins\n",
            "anchor inside a workflow key": "workflows:\n  a:\n    pins: &pins\n      tools:\n        terraform: \"1.16.3\"\n  b:\n    dependencies: *pins\n",
        }.items():
            with self.subTest(name=name):
                rc, err = self.run_check({"workflows/lint.yaml": text})
                self.assertEqual(rc, 1)
                self.assertIn("dependencies alias *pins does not point at a `dependencies: &pins` block", err)

    def test_flow_mapping_on_the_dependencies_line_fails(self):
        text = 'workflows:\n  lint:\n    dependencies: &d {tools: {terraform: "1.16.3"}}\n'
        rc, err = self.run_check({"workflows/lint.yaml": text})
        self.assertEqual(rc, 1)
        self.assertIn("unreadable dependencies line", err)

    def test_merge_key_the_line_scan_cannot_follow_fails_the_cross_check(self):
        pins = 'x-pins: &pins\n  tools:\n    terraform: "1.16.3"\n'
        resolved = {"lint.yaml": {"workflows": {"lint": {"dependencies": {"tools": {"hashicorp/terraform": "1.16.3"}}}}}}
        for name, text in {
            "top-level anchor": pins + "workflows:\n  lint:\n    dependencies:\n      <<: *pins\n",
            "list of aliases": pins + "workflows:\n  lint:\n    dependencies:\n      <<: [*pins]\n",
        }.items():
            with self.subTest(name=name):
                rc, err = self.run_check({"workflows/lint.yaml": text}, describe=resolved)
                self.assertEqual(rc, 1)
                self.assertIn("workflow lint, tool terraform: check-tool-pins read no pin from the file but Atmos resolves 1.16.3", err)

    def test_redefined_anchor_name_is_caught_by_the_cross_check(self):
        text = WORKFLOW.replace("dependencies:", "dependencies: &deps", 1) + (
            "  other:\n    dependencies: *deps\n    steps: []\n"
            '  redefined:\n    x-meta: &deps\n      tools:\n        tflint: "v0.64.9"\n'
            "  late:\n    dependencies: *deps\n    steps: []\n"
        )
        atmos = {"lint.yaml": {"workflows": {
            "lint": {"dependencies": {"tools": {"hashicorp/terraform": "1.16.3", "tflint": "v0.64.0", "wasilibs/go-yamllint": "1.38.0"}}},
            "other": {"dependencies": {"tools": {"hashicorp/terraform": "1.16.3", "tflint": "v0.64.0", "wasilibs/go-yamllint": "1.38.0"}}},
            "late": {"dependencies": {"tools": {"tflint": "v0.64.9"}}},
        }}}
        rc, err = self.run_check({"workflows/lint.yaml": text}, describe=atmos)
        self.assertEqual(rc, 1)
        self.assertIn("workflow late, tool tflint: check-tool-pins read 0.64.0 (line 6) from the file but Atmos resolves 0.64.9", err)
        self.assertIn("workflow late, tool terraform: check-tool-pins read 1.16.3 (line 5) from the file but Atmos resolves no pin", err)

    def test_merge_key_under_components_is_not_a_tools_merge(self):
        text = (
            "workflows:\n  lint:\n    dependencies:\n      tools:\n        terraform: \"1.16.3\"\n"
            "      components:\n        base: &c\n          x: 1\n        derived:\n          <<: *c\n"
        )
        self.assertEqual(self.run_check({"workflows/lint.yaml": text}), (0, ""))

    def test_missing_atmos_fails_clearly(self):
        rc, err = self.run_check({"workflows/lint.yaml": WORKFLOW}, atmos_on_path=True)
        self.assertEqual(rc, 1)
        self.assertIn("atmos is not on PATH", err)
        self.assertIn(check.DESCRIBE_ENV, err)

    def test_atmos_resolving_a_different_version_fails_naming_both(self):
        atmos = {"lint.yaml": {"workflows": {"lint": {"dependencies": {"tools": {
            "hashicorp/terraform": "1.16.4", "tflint": "v0.64.0", "wasilibs/go-yamllint": "1.38.0"}}}}}}
        rc, err = self.run_check({"workflows/lint.yaml": WORKFLOW}, describe=atmos)
        self.assertEqual(rc, 1)
        self.assertIn("workflow lint, tool terraform: check-tool-pins read 1.16.3 (line 5) from the file but Atmos resolves 1.16.4", err)

    def test_merge_key_of_a_dependencies_anchor_is_read_with_local_override(self):
        anchored = WORKFLOW.replace("dependencies:", "dependencies: &deps", 1)
        merged = (
            "workflows:\n  other:\n    dependencies:\n      <<: *deps\n"
            '      tools:\n        tflint: "v0.64.1"\n'
        )
        rc, err = self.run_check({"workflows/lint.yaml": anchored + merged})
        self.assertEqual(rc, 1)
        self.assertIn("tflint is pinned to 2 versions", err)

    def test_flow_dependencies_error_says_to_write_a_block(self):
        for tail in ("{components: [a]}", "[]"):
            with self.subTest(tail=tail):
                rc, err = self.run_check({"stacks/a.yaml": f"components:\n  x:\n    dependencies: {tail}\n"})
                self.assertEqual(rc, 1)
                self.assertIn("write dependencies as a block", err)

    def test_stack_pin_atmos_resolves_joins_the_pool(self):
        stack = lambda tools: {"s": {"components": {"terraform": {"c": {"dependencies": {"tools": tools}}}}}}
        rc, err = self.run_check({"workflows/lint.yaml": WORKFLOW}, stacks=stack({"terraform": "1.16.4"}))
        self.assertEqual(rc, 1)
        self.assertIn("terraform is pinned to 2 versions", err)
        self.assertIn("1.16.4: atmos describe stacks (1x, e.g. s/components/terraform/c)", err)
        # a tool only Atmos sees (hidden behind an anchor) still makes its mentions count
        files = {"workflows/lint.yaml": WORKFLOW, "README.md": "Install jq 1.8.1.\n"}
        rc, err = self.run_check(files, stacks=stack({"jqlang/jq": "1.8.2"}))
        self.assertEqual(rc, 1)
        self.assertIn("jq is pinned to 2 versions", err)
        self.assertIn("1.8.1: README.md:1", err)
        rc, err = self.run_check({"workflows/lint.yaml": WORKFLOW}, stacks=stack({"terraform": "latest"}))
        self.assertEqual(rc, 1)
        self.assertIn("'latest' is not an exact x.y.z pin", err)

    def test_command_pin_atmos_resolves_joins_the_pool(self):
        config = {"commands": [{"name": "sweep", "dependencies": {"tools": {"hashicorp/terraform": "1.16.2"}}}]}
        rc, err = self.run_check({"workflows/lint.yaml": WORKFLOW}, config=config)
        self.assertEqual(rc, 1)
        self.assertIn("1.16.2: atmos describe config (1x, e.g. commands[0])", err)
        agreeing = {"commands": [{"name": "sweep", "dependencies": {"tools": {"hashicorp/terraform": "1.16.3"}}}]}
        self.assertEqual(self.run_check({"workflows/lint.yaml": WORKFLOW}, config=agreeing), (0, ""))

    def test_seam_is_refused_in_ci(self):
        rc, err = self.run_check({"workflows/lint.yaml": WORKFLOW}, ci=True)
        self.assertEqual(rc, 1)
        self.assertIn(f"{check.DESCRIBE_ENV} is a test-only seam and is refused in CI", err)

    def test_workflow_file_atmos_skips_fails_once(self):
        warning = ' WARN  Skipping invalid workflow file file=lint.yaml error="yaml: line 1: did not find expected key"'
        rc, err = self.run_check({"workflows/lint.yaml": WORKFLOW}, describe={}, stderr=warning)
        self.assertEqual(rc, 1)
        self.assertEqual(err.count("check-tool-pins:"), 1, err)
        self.assertIn("workflows/lint.yaml: Atmos skipped this file (WARN  Skipping invalid workflow file", err)

    def test_house_tf_mention_is_checked_but_vendored_and_context_are_not(self):
        stale = "# Terraform 1.16.2 parses it\n"
        vendor = "spec:\n  sources:\n    - component: v\n      targets:\n        - \"components/terraform/v\"\n"
        rc, err = self.run_check({"workflows/lint.yaml": WORKFLOW, "components/terraform/h/main.tf": stale})
        self.assertEqual(rc, 1)
        self.assertIn("1.16.2: components/terraform/h/main.tf:1", err)
        rc, err = self.run_check({
            "workflows/lint.yaml": WORKFLOW,
            "vendor.yaml": vendor,
            "components/terraform/v/main.tf": stale,
            "components/terraform/h/context.tf": stale,
        })
        self.assertEqual((rc, err), (0, ""))
        rc, err = self.run_check({
            "workflows/lint.yaml": WORKFLOW,
            "vendor.yaml": vendor,
            "components/terraform/v/x_override.tf": stale,
        })
        self.assertEqual(rc, 1)
        self.assertIn("1.16.2: components/terraform/v/x_override.tf:1", err)

    def test_no_declarations_fails(self):
        rc, err = self.run_check({"README.md": "nothing\n"})
        self.assertEqual(rc, 1)
        self.assertIn("no dependencies.tools", err)


if __name__ == "__main__":
    unittest.main()
