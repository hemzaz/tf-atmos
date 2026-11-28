"""Tests for the CI auth of the read-only workflows (stdlib only, text slicing; no YAML parser is
installed in the Atmos image): python3 -m unittest workflows/scripts/common/test_ci_auth_workflows.py

E4e2: the plan of terraform-ci.yml, drift-detection.yml and disaster-recovery.yml sign in through
Atmos auth (profiles/github/atmos.yaml), not aws-actions/configure-aws-credentials. The step that runs
atmos sets ATMOS_PROFILE=github, ATMOS_IDENTITY=ci, ATMOS_CI_ROLE_ARN (the derive step's output) and
ATMOS_CI_REGION at STEP level only; no token reaches it at any level (workflow env, job env, container
env, step env, run text, $GITHUB_ENV). The effective env of a step is workflow env + job env + step env,
so each level is read. The slicer reads block-style YAML only, so flow-style or aliased `env:` fails.
Comment lines are ignored everywhere (a comment cannot reach a step).
"""
import pathlib
import re
import unittest

WORKFLOWS = pathlib.Path(__file__).resolve().parents[3] / ".github/workflows"
AUTH_KEYS = {"ATMOS_PROFILE", "ATMOS_IDENTITY", "ATMOS_CI_ROLE_ARN", "ATMOS_CI_REGION"}
# Keys no level may carry (besides the three auth keys that are step-only): anything token- or secret-like.
TOKEN_KEY = re.compile(r"(?i)token|secret|passw|^gh_|^github_|_pat$|^pat_")
TOKEN_VALUE = re.compile(r"\$\{\{\s*(github\.token|secrets\.)")
ARN = "${{ steps.role.outputs.arn }}"
# The stack's own region from the derive step (ci-apply-role-arn.py): never vars, never a literal.
REGION = "${{ steps.role.outputs.region }}"
ATMOS_CALL = re.compile(r"\batmos (terraform|workflow)\b")
ASSIGNED = re.compile(r"\b(ATMOS_CI_ROLE_ARN|ATMOS_PROFILE|ATMOS_IDENTITY|ATMOS_CI_GITHUB_TOKEN|GITHUB_TOKEN|GH_TOKEN)=")
# workflow file -> (job, the signed-in step's name, that step's exact own env keys)
TARGETS = {
    "terraform-ci.yml": ("plan", "Plan", AUTH_KEYS | {"COMPONENT", "STACK", "TFSTATE_ACCESS"}),
    "drift-detection.yml": ("detect-drift", "Plan (detailed exit code)",
                            AUTH_KEYS | {"STACK", "COMPONENTS", "TFSTATE_ACCESS"}),
    "disaster-recovery.yml": ("disaster-recovery", "Run DR workflow", set(AUTH_KEYS)),
}


def code(text: str) -> str:
    """`text` without comment lines."""
    return "".join(line for line in text.splitlines(keepends=True) if not line.lstrip().startswith("#"))


def job_span(text: str, name: str) -> tuple:
    match = re.search(rf"^  {re.escape(name)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", text, re.MULTILINE | re.DOTALL)
    if not match:
        raise AssertionError(f"no job {name}")
    return match.span(1)


def env_keys(text: str, indent=None) -> dict:
    """{KEY: value} of every block-style `env:` mapping in `text`: at exactly `indent` spaces, or at any
    indentation (container env, service env) when `indent` is None."""
    out = {}
    lead = r"[ ]*" if indent is None else " " * indent
    for block in re.finditer(rf"^({lead})env:\n((?:\1  \S.*\n)+)", text, re.MULTILINE):
        for line in block.group(2).splitlines():
            key, _, value = line.strip().partition(":")
            out[key] = value.strip()
    return out


def steps(job_text: str) -> list:
    return re.split(r"(?m)^      - ", job_text.split("\n    steps:\n", 1)[1])[1:]


def problems(text: str, workflow: str) -> list:
    """Every way `text` (a workflow file) breaks the CI auth rules."""
    job, step_name, exact = TARGETS[workflow]
    start, end = job_span(text, job)
    job_text = code(text[start:end])
    head = job_text.split("\n    steps:\n", 1)[0] + "\n"
    workflow_head = code(text.split("\njobs:\n", 1)[0])
    all_steps = steps(job_text)
    errs = []
    # The target: the one step that runs atmos terraform/workflow. A missing, renamed or doubled step fails.
    runs_atmos = [s for s in all_steps if ATMOS_CALL.search(s)]
    if len(runs_atmos) != 1:
        return [f"{len(runs_atmos)} steps run atmos terraform/workflow, want exactly 1"]
    target = runs_atmos[0]
    if not re.search(rf"(?m)^(?:        )?name: {re.escape(step_name)}$", target):
        errs.append(f"the atmos step is not named {step_name!r}")
    step_env = env_keys(target, 8)
    if re.search(r"uses:\s*aws-actions/configure-aws-credentials", text):
        errs.append("configure-aws-credentials is used")
    if set(step_env) != exact:
        errs.append(f"step env keys differ: extra={sorted(set(step_env) - exact)} missing={sorted(exact - set(step_env))}")
    if step_env.get("ATMOS_PROFILE") != "github" or step_env.get("ATMOS_IDENTITY") != "ci":
        errs.append("step must set ATMOS_PROFILE: github and ATMOS_IDENTITY: ci")
    if step_env.get("ATMOS_CI_ROLE_ARN") != ARN:
        errs.append(f"ATMOS_CI_ROLE_ARN is not {ARN}: {step_env.get('ATMOS_CI_ROLE_ARN')!r}")
    if step_env.get("ATMOS_CI_REGION") != REGION:
        errs.append(f"ATMOS_CI_REGION is not {REGION}: {step_env.get('ATMOS_CI_REGION')!r}")
    # Levels that every step inherits: workflow env, job env, container/service env (all `env:` blocks of the head).
    inherited = {"workflow": env_keys(workflow_head), "job": env_keys(head)}
    for level, env in inherited.items():
        stepwise = (AUTH_KEYS - {"ATMOS_CI_REGION"}) & set(env)
        if stepwise:
            errs.append(f"{level}-level auth env {sorted(stepwise)}")
    for level, env in (*inherited.items(), ("step", step_env)):
        if {k for k in env if TOKEN_KEY.search(k)}:
            errs.append(f"{level}-level token-like env key {sorted(k for k in env if TOKEN_KEY.search(k))}")
    # A token by value, whatever the key is called: in the signed-in step, the job head or the workflow head.
    for where, body in (("step", target), ("job head", head), ("workflow head", workflow_head)):
        if TOKEN_VALUE.search(body):
            errs.append(f"{where} uses ${{{{ github.token }}}} or ${{{{ secrets.* }}}}")
    if re.search(r"GITHUB_(ENV|PATH)", job_text):
        errs.append("the job touches $GITHUB_ENV or $GITHUB_PATH (a later step would inherit what it writes)")
    if ASSIGNED.search(job_text):
        errs.append(f"run text assigns an auth key or token: {ASSIGNED.search(job_text).group(0)}")
    # The slicer reads block-style YAML only: refuse what it cannot read.
    for where, body in (("job", job_text), ("workflow", workflow_head)):
        if re.search(r"(?m)^[ \t]*env:[ \t]*[^\s#]", body):
            errs.append(f"flow-style or aliased env: in the {where}")
        if re.search(r"(?m)^[ \t]*<<:|^[ \t]*[\w-]+:[ \t]*[&*]\w|^[ \t]*-[ \t]*[&*]\w", body):
            errs.append(f"YAML anchor or alias in the {where}")
    others = [s for s in all_steps if s != target and set(env_keys(s, 8)) & AUTH_KEYS]
    if others:
        errs.append("an auth key is on a step that does not run atmos terraform/workflow")
    if "id-token: write" not in head:
        errs.append("job lacks id-token: write")
    if not re.search(r"- id: role\n(?:        .*\n)*?        run: python3 workflows/scripts/common/ci-apply-role-arn\.py --kind plan\n",
                     job_text):
        errs.append("no `role` step deriving the ARN with --kind plan")
    if workflow == "disaster-recovery.yml" and '--identity "$ATMOS_IDENTITY"' not in target:
        errs.append('atmos workflow lacks --identity "$ATMOS_IDENTITY"')
    return errs


def edit_job(text: str, workflow: str, fn) -> str:
    start, end = job_span(text, TARGETS[workflow][0])
    return text[:start] + fn(text[start:end]) + text[end:]


class CiAuthWorkflowTest(unittest.TestCase):
    texts = {name: (WORKFLOWS / name).read_text() for name in TARGETS}

    def test_the_workflows_follow_the_rules(self):
        for name, text in self.texts.items():
            self.assertEqual(problems(text, name), [], name)

    def test_every_read_only_workflow_uses_the_profile_and_identity_once(self):
        for name, text in self.texts.items():
            self.assertEqual(text.count("ATMOS_IDENTITY: ci"), 1, name)
            self.assertEqual(text.count("ATMOS_PROFILE: github"), 1, name)

    def test_drift_lists_the_components_in_an_unsigned_step(self):
        text = self.texts["drift-detection.yml"]
        start, end = job_span(text, "detect-drift")
        listing = [s for s in steps(text[start:end]) if "ci-components.py" in code(s)]
        self.assertEqual(len(listing), 1)
        self.assertFalse(set(env_keys(listing[0], 8)) & AUTH_KEYS)
        self.assertNotIn("atmos terraform", code(listing[0]))
        self.assertIn("COMPONENTS: ${{ steps.components.outputs.list }}", text)

    def bad(self, workflow, mutate, expect):
        text = mutate(self.texts[workflow])
        self.assertNotEqual(text, self.texts[workflow], f"{workflow}: the mutation changed nothing")
        errs = problems(text, workflow)
        self.assertTrue(any(expect in e for e in errs), f"{workflow}: want {expect!r} in {errs}")

    def each(self, mutate, expect):
        for name in TARGETS:
            self.bad(name, lambda t: mutate(t, name), expect)

    def test_negative_configure_aws_credentials_back(self):
        self.each(lambda t, n: edit_job(t, n, lambda j: j.replace(
            "    steps:\n", "    steps:\n      - uses: aws-actions/configure-aws-credentials@v6\n", 1)), "configure-aws-credentials")

    def test_negative_token_at_each_level(self):
        self.each(lambda t, n: t.replace("ATMOS_PROFILE: github\n",
                                         "GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}\n          ATMOS_PROFILE: github\n", 1),
                  "step-level token-like")
        self.each(lambda t, n: edit_job(t, n, lambda j: j.replace(
            "\n    steps:\n", "\n    env:\n      ATMOS_CI_GITHUB_TOKEN: x\n    steps:\n", 1)), "job-level token-like")
        self.each(lambda t, n: t.replace("\njobs:\n", "\nenv:\n  GITHUB_TOKEN: ${{ github.token }}\n\njobs:\n", 1),
                  "workflow-level token-like")

    def test_negative_token_under_another_name_or_by_value_only(self):
        self.each(lambda t, n: t.replace("ATMOS_PROFILE: github\n", "GH_TOKEN: x\n          ATMOS_PROFILE: github\n", 1),
                  "step-level token-like")
        self.each(lambda t, n: t.replace("ATMOS_PROFILE: github\n",
                                         "X: ${{ secrets.ANY_PAT }}\n          ATMOS_PROFILE: github\n", 1), "step uses")
        self.each(lambda t, n: t.replace("ATMOS_PROFILE: github\n",
                                         "X: ${{ github.token }}\n          ATMOS_PROFILE: github\n", 1), "step uses")
        self.each(lambda t, n: edit_job(t, n, lambda j: j.replace(
            "\n    steps:\n", "\n    env:\n      NOTHING_SPECIAL: ${{ secrets.ANY_PAT }}\n    steps:\n", 1)), "job head uses")
        self.each(lambda t, n: t.replace("\njobs:\n", "\nenv:\n  NOTHING_SPECIAL: ${{ github.token }}\n\njobs:\n", 1),
                  "workflow head uses")

    def test_negative_container_env_token(self):
        self.each(lambda t, n: edit_job(t, n, lambda j: re.sub(
            r"(    container:\n      image: .*\n)", r"\1      env:\n        GITHUB_TOKEN: ${{ github.token }}\n", j, count=1)),
                  "job-level token-like")

    def test_negative_flow_style_or_aliased_env(self):
        self.each(lambda t, n: edit_job(t, n, lambda j: j.replace("        env:\n", "        env: {GITHUB_TOKEN: x}\n", 1)),
                  "flow-style or aliased env")
        self.each(lambda t, n: edit_job(t, n, lambda j: j.replace("        env:\n", "        env: *x\n", 1)),
                  "flow-style or aliased env")
        self.each(lambda t, n: edit_job(t, n, lambda j: j.replace("    permissions:\n", "    env: &e\n      A: b\n    permissions:\n", 1)),
                  "flow-style or aliased env")

    def test_negative_github_env_write(self):
        self.each(lambda t, n: edit_job(t, n, lambda j: j.replace(
            "--kind plan\n", "--kind plan\n          echo \"GITHUB_TOKEN=x\" >> \"$GITHUB_ENV\"\n", 1)), "GITHUB_ENV")

    def test_negative_github_path_write(self):
        self.each(lambda t, n: edit_job(t, n, lambda j: j.replace(
            "--kind plan\n", "--kind plan\n          echo /tmp/bin >> \"$GITHUB_PATH\"\n", 1)), "GITHUB_PATH")

    def test_negative_inline_assignment_in_run_text(self):
        for prefix in ("GITHUB_TOKEN=x ", "ATMOS_CI_ROLE_ARN=arn:aws:iam::1:role/x ", "ATMOS_IDENTITY=other ",
                       "export ATMOS_PROFILE=fnx-sso; "):
            self.each(lambda t, n: edit_job(t, n, lambda j: re.sub(
                r"(?m)^(\s*(?:run: )?)(atmos (?:terraform plan|workflow)\b)", lambda m: m.group(1) + prefix + m.group(2), j, count=1)),
                      "assigns an auth key or token")

    def test_negative_arn_not_from_the_derive_step(self):
        for bad in ("${{ github.event.pull_request.title }}", "${{ inputs.role }}", "arn:aws:iam::1:role/x"):
            self.each(lambda t, n: t.replace(f"ATMOS_CI_ROLE_ARN: {ARN}", f"ATMOS_CI_ROLE_ARN: {bad}", 1),
                      "ATMOS_CI_ROLE_ARN is not")

    def test_negative_region_not_from_the_derive_step(self):
        for bad in ("${{ github.head_ref }}", "${{ vars.AWS_REGION || 'us-east-1' }}", "${{ vars.AWS_REGION }}", "eu-west-1"):
            self.each(lambda t, n: t.replace(f"ATMOS_CI_REGION: {REGION}", f"ATMOS_CI_REGION: {bad}", 1),
                      "ATMOS_CI_REGION is not")

    def test_negative_missing_auth_key_or_wrong_value(self):
        self.each(lambda t, n: t.replace("          ATMOS_IDENTITY: ci\n", "", 1), "missing")
        self.each(lambda t, n: t.replace("ATMOS_PROFILE: github", "ATMOS_PROFILE: fnx-sso", 1), "ATMOS_PROFILE: github")

    def test_negative_extra_key_on_the_signed_in_step(self):
        self.each(lambda t, n: t.replace("          ATMOS_PROFILE: github\n", "          EXTRA: 1\n          ATMOS_PROFILE: github\n", 1),
                  "step env keys differ")

    def test_negative_kind_mismatch_and_missing_id_token(self):
        self.each(lambda t, n: edit_job(t, n, lambda j: j.replace(
            "ci-apply-role-arn.py --kind plan", "ci-apply-role-arn.py --kind apply", 1)), "--kind plan")
        self.each(lambda t, n: edit_job(t, n, lambda j: j.replace("id-token: write", "id-token: none", 1)), "id-token")

    def test_negative_a_broken_marker_cannot_pass(self):
        """Renaming the step, or breaking the `atmos terraform`/`atmos workflow` text, must fail, never skip."""
        self.each(lambda t, n: edit_job(t, n, lambda j: j.replace(f"name: {TARGETS[n][1]}\n", "name: Renamed\n", 1)), "is not named")
        self.each(lambda t, n: edit_job(t, n, lambda j: re.sub(r"\batmos (terraform|workflow)\b", r"atmos  \1", j)),
                  "want exactly 1")

    def test_negative_a_second_atmos_step_without_auth(self):
        self.each(lambda t, n: edit_job(t, n, lambda j: j.replace(
            "    steps:\n", "    steps:\n      - name: Other\n        run: atmos terraform output x -s y\n", 1)),
                  "want exactly 1")

    def test_negative_auth_key_on_another_step(self):
        self.bad("terraform-ci.yml", lambda t: t.replace(
            "          STACK: ${{ matrix.stack }}\n        run: python3 workflows/scripts/common/ci-apply-role-arn.py",
            "          STACK: ${{ matrix.stack }}\n          ATMOS_IDENTITY: ci\n"
            "        run: python3 workflows/scripts/common/ci-apply-role-arn.py", 1), "does not run atmos")

    def test_dr_workflow_passes_the_identity_flag(self):
        self.bad("disaster-recovery.yml", lambda t: t.replace(' --identity "$ATMOS_IDENTITY"', "", 1), "--identity")


if __name__ == "__main__":
    unittest.main()
