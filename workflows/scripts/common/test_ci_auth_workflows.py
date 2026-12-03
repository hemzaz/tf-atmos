"""Tests for the CI auth of every AWS workflow (stdlib only, text slicing; no YAML parser is
installed in the Atmos image): python3 -m unittest workflows/scripts/common/test_ci_auth_workflows.py

E4e2/E4e3b: the plan of terraform-ci.yml, drift-detection.yml and disaster-recovery.yml, the deploy and
dispatch of terraform-cd.yml and the start and run of in-vpc.yml sign in through Atmos auth
(profiles/github/atmos.yaml), not aws-actions/configure-aws-credentials (none anywhere). The step that
runs atmos sets ATMOS_PROFILE=github, ATMOS_IDENTITY=ci, ATMOS_CI_ROLE_ARN (the derive step's output) and
ATMOS_CI_REGION at STEP level only. No token reaches it at any level (workflow env, job env, container
env, step env, run text, $GITHUB_ENV), except the one exact GITHUB_TOKEN of an apply step that Atmos
Native CI needs (TARGETS "token"), on that step only.
E4f6a: the read-only plan, drift and DR steps also set ATMOS_CI_DNS_ROLE_ARN (only the derive step's dns_arn, the
dns-primary identity's role of the job's own kind) and ATMOS_AUTH_REALM (one per job, so a failed dns-primary
sign-in fails closed instead of reusing an older credentials section; E4f0 D2), at step level, on the signed-in
step only; the plan derive step gets the job's COMPONENT (TARGETS "component"), the others none.
E4f6b: a job that plans or deploys whole stacks derives with --stack-dns (TARGETS "stack_dns"), so dns_arn is the role of
the stack's DNS consumers; a plan-kind job never derives an apply role. terraform-cd.yml's deploy and dispatch carry
both DNS keys too (the dispatch's COMPONENT on its derive and Run steps only, never job-level); in-vpc.yml carries
neither: its persistent self-hosted `run` job never runs a DNS consumer, so it has no realm to clean up. The
effective env of a step is workflow env + job
env + step env, so each level is read. The slicer reads block-style YAML only, so flow-style or aliased
`env:` fails. Comment lines are ignored everywhere (a comment cannot reach a step).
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
# E4f6a: the DNS role of the derive step's own --kind, and the per-job credential realm (TARGETS "realm").
DNS_KEYS = {"ATMOS_CI_DNS_ROLE_ARN", "ATMOS_AUTH_REALM"}
DNS_ARN = "${{ steps.role.outputs.dns_arn }}"
REALM = "{}-${{{{ github.run_id }}}}-${{{{ github.run_attempt }}}}-${{{{ strategy.job-index }}}}"
# The stack's own region from the derive step (ci-apply-role-arn.py): never vars, never a literal.
REGION = "${{ steps.role.outputs.region }}"
# The runner pool's region (the github-runners instance's vars.region): only in-vpc.yml's `start`, where the
# aws CLI must reach the pool's own Auto Scaling group.
POOL_REGION = "${{ inputs.region }}"
# A step that runs atmos terraform/workflow, or deploy-component.sh (which runs atmos terraform).
ATMOS_CALL = re.compile(r"\batmos (terraform|workflow)\b|deploy-component\.sh")
ASSIGNED = re.compile(r"\b(ATMOS_CI_ROLE_ARN|ATMOS_CI_DNS_ROLE_ARN|ATMOS_AUTH_REALM|ATMOS_PROFILE|ATMOS_IDENTITY|ATMOS_CI_GITHUB_TOKEN|GITHUB_TOKEN|GH_TOKEN)=")
IDENTITY_FLAG = '--identity "$ATMOS_IDENTITY"'
SECRETS_TOKEN = "${{ secrets.GITHUB_TOKEN }}"
JOB_TOKEN = "${{ github.token }}"


# terraform-cd.yml's dispatch derives the plan role for a plan and the apply role for a deploy.
PER_ACTION = "per-action"
ROLE_KIND_EXPR = "${{ inputs.action == 'plan' && 'plan' || 'apply' }}"
STATE_ACCESS_EXPR = "${{ inputs.action == 'plan' && 'read' || '' }}"
PER_KINDS = {PER_ACTION: (ROLE_KIND_EXPR, STATE_ACCESS_EXPR)}


def target(step, own, kind, region=REGION, token=None, realm=None, component=None, stack_dns=False):
    """step: the signed-in step's name; own: its env keys besides the four auth keys; kind: the derive
    step's --kind; region: ATMOS_CI_REGION's exact value; token: the exact GITHUB_TOKEN value it may carry;
    realm: the ATMOS_AUTH_REALM prefix (the step then carries DNS_KEYS); component: the derive step's exact
    COMPONENT (None: no COMPONENT reaches it); stack_dns: the derive step passes --stack-dns (whole-stack dns_arn)."""
    return {"step": step, "exact": AUTH_KEYS | set(own) | ({"GITHUB_TOKEN"} if token else set()) | (DNS_KEYS if realm else set()),
            "kind": kind, "region": region, "token": token, "realm": realm and REALM.format(realm), "component": component,
            "stack_dns": stack_dns}


# (workflow file, job) -> the signed-in step
TARGETS = {
    ("terraform-ci.yml", "plan"): target("Plan", {"COMPONENT", "STACK", "TFSTATE_ACCESS"}, "plan", realm="ci-plan",
                                         component="${{ matrix.component }}"),
    ("drift-detection.yml", "detect-drift"): target("Plan (detailed exit code)", {"STACK", "COMPONENTS", "TFSTATE_ACCESS"}, "plan",
                                                    realm="drift", stack_dns=True),
    ("disaster-recovery.yml", "disaster-recovery"): target("Run DR workflow", set(), "plan", realm="dr"),
    ("terraform-cd.yml", "deploy-affected"): target("Deploy affected components", {"BASE_SHA"}, "apply", token=SECRETS_TOKEN,
                                                    realm="cd-deploy", stack_dns=True),
    ("terraform-cd.yml", "dispatch"): target("Run", {"COMPONENT", "TFSTATE_ACCESS"}, PER_ACTION, token=SECRETS_TOKEN,
                                             realm="cd-dispatch", component="${{ inputs.component }}", stack_dns=True),
    ("in-vpc.yml", "start"): target("Start one runner (the pool's +1 start policy)", {"ASG"}, "apply", region=POOL_REGION),
    ("in-vpc.yml", "run"): target("Run", set(), "apply", token=JOB_TOKEN),
}
FILES = sorted({workflow for workflow, _ in TARGETS})
DNS_TARGETS = [key for key, spec in TARGETS.items() if spec["realm"]]


def code(text: str) -> str:
    """`text` without comment lines."""
    return "".join(line for line in text.splitlines(keepends=True) if not line.lstrip().startswith("#"))


def job_span(text: str, name: str) -> tuple:
    match = re.search(rf"^  {re.escape(name)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", text, re.MULTILINE | re.DOTALL)
    if not match:
        raise AssertionError(f"no job {name}")
    return match.span(1)


def env_pairs(text: str, indent=None) -> list:
    """[(KEY, value)] of every block-style `env:` mapping in `text`: at exactly `indent` spaces, or at any
    indentation (container env, service env) when `indent` is None."""
    out = []
    lead = r"[ ]*" if indent is None else " " * indent
    for block in re.finditer(rf"^({lead})env:\n((?:\1  \S.*\n)+)", text, re.MULTILINE):
        for line in block.group(2).splitlines():
            key, _, value = line.strip().partition(":")
            out.append((key, value.strip()))
    return out


def env_keys(text: str, indent=None) -> dict:
    return dict(env_pairs(text, indent))


def steps(job_text: str) -> list:
    return re.split(r"(?m)^      - ", job_text.split("\n    steps:\n", 1)[1])[1:]


def problems(text: str, key: tuple) -> list:
    """Every way `text` (the workflow file key[0]) breaks the CI auth rules for its job key[1]."""
    spec = TARGETS[key]
    start, end = job_span(text, key[1])
    job_text = code(text[start:end])
    head = job_text.split("\n    steps:\n", 1)[0] + "\n"
    workflow_head = code(text.split("\njobs:\n", 1)[0])
    all_steps = steps(job_text)
    errs = []
    # The target: the one step that runs atmos terraform/workflow. A missing, renamed or doubled step fails.
    runs_atmos = [s for s in all_steps if ATMOS_CALL.search(s)]
    if len(runs_atmos) != 1:
        return [f"{len(runs_atmos)} steps run atmos terraform/workflow, want exactly 1"]
    signed = runs_atmos[0]
    if not re.search(rf"(?m)^(?:        )?name: {re.escape(spec['step'])}$", signed):
        errs.append(f"the atmos step is not named {spec['step']!r}")
    pairs = env_pairs(signed, 8)
    step_env = dict(pairs)
    if len(pairs) != len(step_env):
        errs.append("duplicate env key on the signed-in step")
    if re.search(r"uses:\s*aws-actions/configure-aws-credentials", code(text)):
        errs.append("configure-aws-credentials is used")
    if set(step_env) != spec["exact"]:
        errs.append(f"step env keys differ: extra={sorted(set(step_env) - spec['exact'])} missing={sorted(spec['exact'] - set(step_env))}")
    if step_env.get("ATMOS_PROFILE") != "github" or step_env.get("ATMOS_IDENTITY") != "ci":
        errs.append("step must set ATMOS_PROFILE: github and ATMOS_IDENTITY: ci")
    if step_env.get("ATMOS_CI_ROLE_ARN") != ARN:
        errs.append(f"ATMOS_CI_ROLE_ARN is not {ARN}: {step_env.get('ATMOS_CI_ROLE_ARN')!r}")
    if step_env.get("ATMOS_CI_REGION") != spec["region"]:
        errs.append(f"ATMOS_CI_REGION is not {spec['region']}: {step_env.get('ATMOS_CI_REGION')!r}")
    if spec["realm"] and step_env.get("ATMOS_CI_DNS_ROLE_ARN") != DNS_ARN:
        errs.append(f"ATMOS_CI_DNS_ROLE_ARN is not {DNS_ARN}: {step_env.get('ATMOS_CI_DNS_ROLE_ARN')!r}")
    if spec["realm"] and step_env.get("ATMOS_AUTH_REALM") != spec["realm"]:
        errs.append(f"ATMOS_AUTH_REALM is not {spec['realm']}: {step_env.get('ATMOS_AUTH_REALM')!r}")
    # The one token an apply step may carry: this key, this value, this step.
    allowed = {"GITHUB_TOKEN"} if spec["token"] else set()
    if spec["token"] and step_env.get("GITHUB_TOKEN") != spec["token"]:
        errs.append(f"GITHUB_TOKEN is not {spec['token']}: {step_env.get('GITHUB_TOKEN')!r}")
    # Levels that every step inherits: workflow env, job env, container/service env (all `env:` blocks of the head).
    inherited = {"workflow": env_keys(workflow_head), "job": env_keys(head)}
    for level, env in inherited.items():
        stepwise = (AUTH_KEYS - {"ATMOS_CI_REGION"} | DNS_KEYS) & set(env)
        if stepwise:
            errs.append(f"{level}-level auth env {sorted(stepwise)}")
    for level, env in (*inherited.items(), ("step", step_env)):
        tokens = {k for k in env if TOKEN_KEY.search(k)} - (allowed if level == "step" else set())
        if tokens:
            errs.append(f"{level}-level token-like env key {sorted(tokens)}")
    # A token by value, whatever the key is called: in the signed-in step (but its one allowed line), the job
    # head or the workflow head.
    body = signed.replace(f"GITHUB_TOKEN: {spec['token']}", "", 1) if spec["token"] else signed
    for where, text_ in (("step", body), ("job head", head), ("workflow head", workflow_head)):
        if TOKEN_VALUE.search(text_):
            errs.append(f"{where} uses ${{{{ github.token }}}} or ${{{{ secrets.* }}}}")
    if re.search(r"GITHUB_(ENV|PATH)", job_text):
        errs.append("the job touches $GITHUB_ENV or $GITHUB_PATH (a later step would inherit what it writes)")
    if ASSIGNED.search(job_text):
        errs.append(f"run text assigns an auth key or token: {ASSIGNED.search(job_text).group(0)}")
    # The slicer reads block-style YAML only: refuse what it cannot read.
    for where, body_ in (("job", job_text), ("workflow", workflow_head)):
        if re.search(r"(?m)^[ \t]*env:[ \t]*[^\s#]", body_):
            errs.append(f"flow-style or aliased env: in the {where}")
        if re.search(r"(?m)^[ \t]*<<:|^[ \t]*[\w-]+:[ \t]*[&*]\w|^[ \t]*-[ \t]*[&*]\w", body_):
            errs.append(f"YAML anchor or alias in the {where}")
    others = [s for s in all_steps if s != signed and set(env_keys(s, 8)) & (AUTH_KEYS | DNS_KEYS)]
    if others:
        errs.append("an auth key is on a step that does not run atmos terraform/workflow")
    # Apply jobs only (a plan job's PR-comment step legitimately holds the token, terraform-ci.yml).
    if spec["kind"] != "plan" and [s for s in all_steps if s != signed and any(TOKEN_KEY.search(k) for k in env_keys(s, 8))]:
        errs.append("a token-like env key is on a step other than the signed-in one")
    if "id-token: write" not in head:
        errs.append("job lacks id-token: write")
    kind = spec["kind"]
    flag = ('"$ROLE_KIND"' if kind in PER_KINDS else kind) + (" --stack-dns" if spec["stack_dns"] else "")
    if kind == "plan" and re.search(r"--kind\s+apply\b", job_text):
        errs.append("a plan job derives an apply role")
    if job_text.count("ci-apply-role-arn.py") != 1 or not re.search(
            rf"- id: role\n(?:        .*\n)*?        run: python3 workflows/scripts/common/ci-apply-role-arn\.py --kind {re.escape(flag)}\n", job_text):
        errs.append(f"no single `role` step deriving the ARN with --kind {flag}")
    if spec["realm"]:
        # A DNS consumer's COMPONENT reaches the derive step only as the job plans it, on that step.
        role_step = re.search(r"- id: role\n(?:        .*\n)*?        run: python3 [^\n]*ci-apply-role-arn[^\n]*\n", job_text)
        if not role_step or dict(env_pairs(role_step.group(0), 8)).get("COMPONENT") != spec["component"]:
            errs.append(f"COMPONENT on the role step is not {spec['component']}")
        if any("COMPONENT" in env for env in inherited.values()):
            errs.append("a job- or workflow-level COMPONENT reaches the derive step")
    if kind in PER_KINDS:
        role_expr, state_expr = PER_KINDS[kind]
        role_step = re.search(r"- id: role\n(?:        .*\n)*?        run: python3 [^\n]*ci-apply-role-arn[^\n]*\n", job_text)
        if not role_step or dict(env_pairs(role_step.group(0), 8)).get("ROLE_KIND") != role_expr:
            errs.append(f"ROLE_KIND is not {role_expr} on the role step")
        if step_env.get("TFSTATE_ACCESS") != state_expr:
            errs.append(f"TFSTATE_ACCESS is not {state_expr}: {step_env.get('TFSTATE_ACCESS')!r}")
    if kind == PER_ACTION:
        # The deploy (else) branch must not pass -lock=false: only the plan branch is lock-free.
        branches = re.search(r'if \[ "\$ACTION" = plan \]; then\n(.*?)\n\s*else\n(.*?)\n\s*fi\n', signed, re.S)
        if not branches:
            errs.append("no plan/deploy branches around the atmos call")
        elif "-lock=false" in branches.group(2):
            errs.append("the deploy branch runs with -lock=false")
        if not re.search(r'if \[ "\$ACTION" = plan \]; then\n\s*atmos terraform plan [^\n]*-- -lock=false', signed):
            errs.append("a dispatched plan does not run with -lock=false")
    # atmos workflow does not hand ATMOS_IDENTITY to its shell steps (C2): every call passes it.
    for call in re.findall(r"\batmos workflow\b[^\n]*", signed):
        if IDENTITY_FLAG not in call:
            errs.append(f'atmos workflow lacks {IDENTITY_FLAG}: {call}')
    return errs


def dns_outside_ci_steps(text: str) -> list:
    """The `env:` blocks of a workflow file that carry a DNS_KEYS key outside a step that selects the ci identity."""
    return [block.group(0) for block in re.finditer(r"(?m)^([ ]*)env:\n((?:\1  \S.*\n)+)", code(text))
            if set(env_keys(block.group(0))) & DNS_KEYS and (block.group(1) != " " * 8 or "ATMOS_IDENTITY: ci\n" not in block.group(2))]


def shared_realms(texts) -> list:
    """ATMOS_AUTH_REALM values that more than one step of the given workflow texts sets: each job has its own."""
    realms = [value for text in texts for key, value in env_pairs(code(text)) if key == "ATMOS_AUTH_REALM"]
    return sorted({realm for realm in realms if realms.count(realm) > 1})


def edit_job(text: str, key: tuple, fn) -> str:
    start, end = job_span(text, key[1])
    return text[:start] + fn(text[start:end]) + text[end:]


class CiAuthWorkflowTest(unittest.TestCase):
    texts = {name: (WORKFLOWS / name).read_text() for name in FILES}

    def test_the_workflows_follow_the_rules(self):
        for key in TARGETS:
            self.assertEqual(problems(self.texts[key[0]], key), [], key)

    def test_no_workflow_uses_configure_aws_credentials(self):
        for path in sorted(WORKFLOWS.glob("*.y*ml")):
            self.assertNotRegex(code(path.read_text()), r"aws-actions/configure-aws-credentials", path.name)

    def test_only_the_signed_in_steps_select_the_profile_and_identity(self):
        """Every workflow's identity count is its targets': a new signed step, or one in another file, is a new target."""
        for path in sorted(WORKFLOWS.glob("*.y*ml")):
            wanted = sum(1 for workflow, _ in TARGETS if workflow == path.name)
            text = code(path.read_text())
            self.assertEqual(len(re.findall(r"\bATMOS_IDENTITY:", text)), wanted, path.name)
            self.assertEqual(len(re.findall(r"\bATMOS_PROFILE:", text)), wanted, path.name)
            self.assertEqual(len(re.findall(r"\bATMOS_CI_ROLE_ARN:", text)), wanted, path.name)
            dns_wanted = sum(1 for workflow, _ in DNS_TARGETS if workflow == path.name)
            for key in sorted(DNS_KEYS):
                self.assertEqual(len(re.findall(rf"\b{key}:", text)), dns_wanted, (path.name, key))
            self.assertEqual(dns_outside_ci_steps(text), [], path.name)

    def test_each_job_has_its_own_realm_and_only_the_plan_derive_gets_a_component(self):
        self.assertEqual(len({TARGETS[key]["realm"] for key in DNS_TARGETS}), len(DNS_TARGETS))
        self.assertEqual(shared_realms(path.read_text() for path in sorted(WORKFLOWS.glob("*.y*ml"))), [])
        self.assertEqual({key: TARGETS[key]["component"] for key in DNS_TARGETS}, {
            ("terraform-ci.yml", "plan"): "${{ matrix.component }}", ("drift-detection.yml", "detect-drift"): None,
            ("disaster-recovery.yml", "disaster-recovery"): None, ("terraform-cd.yml", "deploy-affected"): None,
            ("terraform-cd.yml", "dispatch"): "${{ inputs.component }}"})
        # Per file: CD's two signed steps carry the DNS keys, in-vpc.yml's none (no DNS consumer runs in the cluster).
        self.assertEqual({name: sum(1 for workflow, _ in DNS_TARGETS if workflow == name) for name in FILES}, {
            "disaster-recovery.yml": 1, "drift-detection.yml": 1, "in-vpc.yml": 0, "terraform-cd.yml": 2, "terraform-ci.yml": 1})

    def test_every_signed_in_step_selects_the_ci_identity(self):
        for name, text in self.texts.items():
            wanted = sum(1 for workflow, _ in TARGETS if workflow == name)
            self.assertEqual(text.count("ATMOS_IDENTITY: ci"), wanted, name)
            self.assertEqual(text.count("ATMOS_PROFILE: github"), wanted, name)

    def test_the_apply_jobs_derive_the_apply_role_and_the_read_only_jobs_the_plan_role(self):
        self.assertEqual({k: v["kind"] for k, v in TARGETS.items()}, {
            ("terraform-ci.yml", "plan"): "plan", ("drift-detection.yml", "detect-drift"): "plan",
            ("disaster-recovery.yml", "disaster-recovery"): "plan", ("terraform-cd.yml", "deploy-affected"): "apply",
            ("terraform-cd.yml", "dispatch"): PER_ACTION, ("in-vpc.yml", "start"): "apply", ("in-vpc.yml", "run"): "apply"})

    def test_the_in_vpc_start_signs_in_through_the_pool_region_and_the_run_through_the_stack_region(self):
        self.assertEqual(TARGETS[("in-vpc.yml", "start")]["region"], POOL_REGION)
        self.assertEqual(TARGETS[("in-vpc.yml", "run")]["region"], REGION)
        self.assertEqual(sum(v["region"] == POOL_REGION for v in TARGETS.values()), 1)

    def test_drift_lists_the_components_in_an_unsigned_step(self):
        text = self.texts["drift-detection.yml"]
        start, end = job_span(text, "detect-drift")
        listing = [s for s in steps(text[start:end]) if "ci-components.py" in code(s)]
        self.assertEqual(len(listing), 1)
        self.assertFalse(set(env_keys(listing[0], 8)) & AUTH_KEYS)
        self.assertNotIn("atmos terraform", code(listing[0]))
        self.assertIn("COMPONENTS: ${{ steps.components.outputs.list }}", text)

    def test_the_cd_describe_and_check_steps_are_unsigned(self):
        """The affected-stacks job never signs in; the dispatch job's stack check and validate run before/without it."""
        text = self.texts["terraform-cd.yml"]
        self.assertNotIn("id-token", code(text[slice(*job_span(text, "affected-stacks"))]))
        start, end = job_span(text, "dispatch")
        for step in steps(code(text[start:end])):
            if "ci-stacks.py --check" in step or "atmos validate stacks" in step:
                self.assertFalse(set(env_keys(step, 8)) & AUTH_KEYS)

    def bad(self, key, mutate, expect):
        text = mutate(self.texts[key[0]])
        self.assertNotEqual(text, self.texts[key[0]], f"{key}: the mutation changed nothing")
        errs = problems(text, key)
        self.assertTrue(any(expect in e for e in errs), f"{key}: want {expect!r} in {errs}")

    def each(self, mutate, expect, keys=None):
        """Apply `mutate(job_text, key)` to the job of each target (the others stay as they are)."""
        for key in keys or TARGETS:
            self.bad(key, lambda t: edit_job(t, key, lambda j: mutate(j, key)), expect)

    def each_file(self, mutate, expect):
        """Apply `mutate(file_text, key)` to the whole workflow file of each target."""
        for key in TARGETS:
            self.bad(key, lambda t: mutate(t, key), expect)

    def test_negative_configure_aws_credentials_back(self):
        self.each(lambda j, k: j.replace("    steps:\n", "    steps:\n      - uses: aws-actions/configure-aws-credentials@v6\n", 1),
                  "configure-aws-credentials")

    def test_negative_token_at_each_level(self):
        self.each(lambda j, k: j.replace("ATMOS_PROFILE: github\n", "GITHUB_TOKEN: x\n          ATMOS_PROFILE: github\n", 1),
                  "step-level token-like", [k for k, v in TARGETS.items() if not v["token"]])
        self.each(lambda j, k: j.replace("ATMOS_PROFILE: github\n", "GH_TOKEN: x\n          ATMOS_PROFILE: github\n", 1),
                  "step-level token-like")
        self.each(lambda j, k: j.replace("\n    steps:\n", "\n    env:\n      ATMOS_CI_GITHUB_TOKEN: x\n    steps:\n", 1),
                  "job-level token-like")
        self.each_file(lambda t, k: t.replace("\njobs:\n", "\nenv:\n  GITHUB_TOKEN: ${{ github.token }}\n\njobs:\n", 1),
                       "workflow-level token-like")

    def test_negative_the_apply_token_back_at_job_level_or_a_different_value(self):
        keys = [k for k, v in TARGETS.items() if v["token"]]
        self.assertEqual(len(keys), 3)
        self.each(lambda j, k: j.replace("\n    steps:\n", "\n    env:\n      GITHUB_TOKEN: x\n    steps:\n", 1),
                  "job-level token-like", keys)
        self.each(lambda j, k: re.sub(r"(?m)^(\s+GITHUB_TOKEN: ).*$", r"\1${{ secrets.OTHER }}", j, count=1),
                  "GITHUB_TOKEN is not", keys)
        self.each(lambda j, k: j.replace(f"GITHUB_TOKEN: {TARGETS[k]['token']}\n", f"GITHUB_TOKEN: {TARGETS[k]['token']}\n"
                                         f"          GITHUB_TOKEN: {TARGETS[k]['token']}\n", 1), "duplicate env key", keys)
        self.each(lambda j, k: j.replace(f"          GITHUB_TOKEN: {TARGETS[k]['token']}\n", "", 1),
                  "step env keys differ", keys)

    def test_negative_a_token_on_another_step(self):
        self.each(lambda j, k: j.replace("    steps:\n", "    steps:\n      - name: Other\n        env:\n          GITHUB_TOKEN: x\n"
                                         "        run: echo hi\n", 1), "other than the signed-in one",
                  [k for k, v in TARGETS.items() if v["kind"] == "apply"])

    def test_negative_token_under_another_name_or_by_value_only(self):
        self.each(lambda j, k: j.replace("ATMOS_PROFILE: github\n", "X: ${{ secrets.ANY_PAT }}\n          ATMOS_PROFILE: github\n", 1),
                  "step uses")
        self.each(lambda j, k: j.replace("ATMOS_PROFILE: github\n", "X: ${{ github.token }}\n          ATMOS_PROFILE: github\n", 1),
                  "step uses")
        self.each(lambda j, k: j.replace("\n    steps:\n", "\n    env:\n      NOTHING_SPECIAL: ${{ secrets.ANY_PAT }}\n    steps:\n", 1),
                  "job head uses")
        self.each_file(lambda t, k: t.replace("\njobs:\n", "\nenv:\n  NOTHING_SPECIAL: ${{ github.token }}\n\njobs:\n", 1),
                       "workflow head uses")

    def test_negative_container_env_token(self):
        self.each(lambda j, k: re.sub(r"(    container:\n      image: .*\n)", r"\1      env:\n        GITHUB_TOKEN: ${{ github.token }}\n",
                                      j, count=1), "job-level token-like")

    def test_negative_flow_style_or_aliased_env(self):
        self.each(lambda j, k: j.replace("        env:\n", "        env: {GITHUB_TOKEN: x}\n", 1), "flow-style or aliased env")
        self.each(lambda j, k: j.replace("        env:\n", "        env: *x\n", 1), "flow-style or aliased env")
        self.each(lambda j, k: j.replace("    permissions:\n", "    env: &e\n      A: b\n    permissions:\n", 1) if "    permissions:\n" in j
                  else j.replace("    steps:\n", "    env: &e\n      A: b\n    steps:\n", 1), "flow-style or aliased env")

    def test_negative_github_env_and_path_writes(self):
        self.each(lambda j, k: re.sub(r"(--kind [^\n]+\n)", r'\1          echo "GITHUB_TOKEN=x" >> "$GITHUB_ENV"\n', j, count=1),
                  "GITHUB_ENV")
        self.each(lambda j, k: re.sub(r"(--kind [^\n]+\n)", r'\1          echo /tmp/bin >> "$GITHUB_PATH"\n', j, count=1),
                  "GITHUB_PATH")

    def test_negative_inline_assignment_in_run_text(self):
        for prefix in ("GITHUB_TOKEN=x ", "ATMOS_CI_ROLE_ARN=arn:aws:iam::1:role/x ", "ATMOS_IDENTITY=other ",
                       "export ATMOS_PROFILE=fnx-sso; "):
            self.each(lambda j, k: re.sub(r"(?m)^(\s*(?:run: )?)(atmos (?:terraform|workflow)\b|bash workflows/\S*deploy-component\.sh)",
                                          lambda m: m.group(1) + prefix + m.group(2), j, count=1)
                      if re.search(r"(?m)^(\s*(?:run: )?)(atmos (?:terraform|workflow)\b|bash workflows/\S*deploy-component\.sh)", j)
                      else j.replace("components=", prefix + "components=", 1), "assigns an auth key or token")

    def test_negative_arn_not_from_the_derive_step(self):
        for bad in ("${{ github.event.pull_request.title }}", "${{ inputs.role }}", "arn:aws:iam::1:role/x"):
            self.each(lambda j, k: j.replace(f"ATMOS_CI_ROLE_ARN: {ARN}", f"ATMOS_CI_ROLE_ARN: {bad}", 1), "ATMOS_CI_ROLE_ARN is not")

    def test_negative_region_not_from_the_right_source(self):
        for bad in ("${{ github.head_ref }}", "${{ vars.AWS_REGION || 'us-east-1' }}", "${{ vars.AWS_REGION }}", "eu-west-1"):
            self.each(lambda j, k: j.replace(f"ATMOS_CI_REGION: {TARGETS[k]['region']}", f"ATMOS_CI_REGION: {bad}", 1),
                      "ATMOS_CI_REGION is not")
        # Each region is exact: the stack's everywhere but the pool's in `start`, never the other way round.
        self.each(lambda j, k: j.replace(f"ATMOS_CI_REGION: {TARGETS[k]['region']}",
                                         f"ATMOS_CI_REGION: {POOL_REGION if TARGETS[k]['region'] == REGION else REGION}", 1),
                  "ATMOS_CI_REGION is not")

    def test_negative_missing_auth_key_or_wrong_value(self):
        self.each(lambda j, k: j.replace("          ATMOS_IDENTITY: ci\n", "", 1), "missing")
        self.each(lambda j, k: j.replace("ATMOS_PROFILE: github", "ATMOS_PROFILE: fnx-sso", 1), "ATMOS_PROFILE: github")

    def test_negative_extra_key_on_the_signed_in_step(self):
        self.each(lambda j, k: j.replace("          ATMOS_PROFILE: github\n", "          EXTRA: 1\n          ATMOS_PROFILE: github\n", 1),
                  "step env keys differ")

    def test_negative_kind_mismatch_and_missing_id_token(self):
        self.each(lambda j, k: re.sub(r"--kind (plan|apply)( --stack-dns)?\n",
                                      lambda m: f"--kind {'apply' if m.group(1) == 'plan' else 'plan'}{m.group(2) or ''}\n", j, count=1), "--kind", [k for k, v in TARGETS.items() if v["kind"] not in PER_KINDS])
        self.each(lambda j, k: j.replace("id-token: write", "id-token: none", 1), "id-token")
        self.each(lambda j, k: j.replace("    steps:\n", "    steps:\n      - id: second\n        run: python3 workflows/scripts/common/"
                                         "ci-apply-role-arn.py --kind plan\n", 1), "single `role` step")

    def test_negative_the_dispatch_role_kind_and_state_access_follow_the_action(self):
        key = ("terraform-cd.yml", "dispatch")
        for old, new, expect in (
                (' --kind "$ROLE_KIND"', " --kind apply", "no single `role` step"),
                (' --kind "$ROLE_KIND"', " --kind plan", "no single `role` step"),
                (ROLE_KIND_EXPR, "apply", "ROLE_KIND is not"),
                (ROLE_KIND_EXPR, "${{ inputs.action == 'deploy' && 'apply' || 'plan' }}", "ROLE_KIND is not"),
                (STATE_ACCESS_EXPR, "", "TFSTATE_ACCESS is not"),
                (STATE_ACCESS_EXPR, "read", "TFSTATE_ACCESS is not"),
                ("-- -lock=false", "", "-lock=false")):
            self.bad(key, lambda t: edit_job(t, key, lambda j: j.replace(old, new, 1)), expect)
        # -lock=false leaking into the deploy (else) branch fails.
        self.bad(key, lambda t: edit_job(t, key, lambda j: j.replace(
            'atmos terraform "$ACTION" "$component" -s "$STACK" </dev/null',
            'atmos terraform "$ACTION" "$component" -s "$STACK" -- -lock=false </dev/null', 1)),
            "the deploy branch runs with -lock=false")
        # Dropping the whole ROLE_KIND env (the step then reads an unset variable) fails too.
        self.bad(key, lambda t: edit_job(t, key, lambda j: j.replace(f"        env:\n          ROLE_KIND: {ROLE_KIND_EXPR}\n", "", 1)),
                 "ROLE_KIND is not")

    def test_negative_a_broken_marker_cannot_pass(self):
        """Renaming the step, or breaking the `atmos terraform`/`atmos workflow`/deploy-component.sh text, must fail, never skip."""
        self.each(lambda j, k: j.replace(f"name: {TARGETS[k]['step']}\n", "name: Renamed\n", 1), "is not named")
        self.each(lambda j, k: re.sub(r"deploy-component\.sh", "deploy-component .sh", re.sub(r"\batmos (terraform|workflow)\b", r"atmos  \1", j)),
                  "want exactly 1")

    def test_negative_a_second_atmos_step_without_auth(self):
        self.each(lambda j, k: j.replace("    steps:\n", "    steps:\n      - name: Other\n        run: atmos terraform output x -s y\n", 1),
                  "want exactly 1")

    def test_negative_auth_key_on_another_step(self):
        self.each(lambda j, k: j.replace("    steps:\n", "    steps:\n      - name: Other\n        env:\n          ATMOS_IDENTITY: ci\n"
                                         "        run: echo hi\n", 1), "does not run atmos")

    def test_negative_dns_arn_not_from_the_derive_steps_dns_output(self):
        for bad in ("${{ inputs.dns_arn }}", "${{ inputs.role }}", ARN, "arn:aws:iam::1:role/x", "${{ vars.DNS_ROLE_ARN }}", ""):
            self.each(lambda j, k: j.replace(f"ATMOS_CI_DNS_ROLE_ARN: {DNS_ARN}", f"ATMOS_CI_DNS_ROLE_ARN: {bad}", 1),
                      "ATMOS_CI_DNS_ROLE_ARN is not", DNS_TARGETS)

    def test_the_whole_stack_jobs_derive_with_stack_dns(self):
        self.assertEqual(sorted(k for k, v in TARGETS.items() if v["stack_dns"]), [
            ("drift-detection.yml", "detect-drift"), ("terraform-cd.yml", "deploy-affected"), ("terraform-cd.yml", "dispatch")])
        deploy = ("terraform-cd.yml", "deploy-affected")
        self.bad(deploy, lambda t: edit_job(t, deploy, lambda j: j.replace(" --kind apply --stack-dns\n", " --kind apply\n", 1)),
                 "--kind apply --stack-dns")
        drift, plan = ("drift-detection.yml", "detect-drift"), ("terraform-ci.yml", "plan")
        # Dropped from a whole-stack job, or added to the per-component plan, either fails.
        self.bad(drift, lambda t: edit_job(t, drift, lambda j: j.replace(" --kind plan --stack-dns\n", " --kind plan\n", 1)),
                 "--kind plan --stack-dns")
        self.bad(plan, lambda t: edit_job(t, plan, lambda j: j.replace(" --kind plan\n", " --kind plan --stack-dns\n", 1)),
                 "no single `role` step")

    def test_negative_a_plan_job_deriving_an_apply_role(self):
        for key in [k for k, v in TARGETS.items() if v["kind"] == "plan"]:
            self.bad(key, lambda t, key=key: edit_job(t, key, lambda j: j.replace("    steps:\n", "    steps:\n      - name: Other\n"
                                                                                    "        run: echo --kind apply\n", 1)),
                     "a plan job derives an apply role")

    def test_negative_a_plan_job_carrying_an_apply_dns_output(self):
        self.each(lambda j, k: j.replace("    steps:\n", "    steps:\n      - id: apply\n        run: python3 workflows/scripts/common/"
                                         "ci-apply-role-arn.py --kind apply\n", 1).replace(
                      f"ATMOS_CI_DNS_ROLE_ARN: {DNS_ARN}", "ATMOS_CI_DNS_ROLE_ARN: ${{ steps.apply.outputs.dns_arn }}", 1),
                  "ATMOS_CI_DNS_ROLE_ARN is not", DNS_TARGETS)

    def test_negative_dns_keys_at_job_or_workflow_level_or_on_another_step(self):
        for line in (f"ATMOS_CI_DNS_ROLE_ARN: {DNS_ARN}", "ATMOS_AUTH_REALM: shared"):
            def job_env(j, k, line=line):
                if "\n    env:\n" in j:
                    return j.replace("\n    env:\n", f"\n    env:\n      {line}\n", 1)
                return j.replace("\n    steps:\n", f"\n    env:\n      {line}\n    steps:\n", 1)
            self.each(job_env, "job-level auth env")
            for key in TARGETS:
                self.bad(key, lambda t, line=line: t.replace("\njobs:\n", f"\nenv:\n  {line}\n\njobs:\n", 1), "workflow-level auth env")
            self.each(lambda j, k, line=line: j.replace("    steps:\n", f"    steps:\n      - name: Other\n        env:\n          {line}\n"
                                                        "        run: echo hi\n", 1), "does not run atmos")
        text = self.texts["terraform-ci.yml"]
        self.assertTrue(dns_outside_ci_steps(text.replace("\njobs:\n", f"\nenv:\n  ATMOS_CI_DNS_ROLE_ARN: {DNS_ARN}\n\njobs:\n", 1)))
        self.assertTrue(dns_outside_ci_steps(text.replace("ATMOS_IDENTITY: ci\n", "ATMOS_IDENTITY: other\n", 1)))

    def test_negative_missing_or_shared_realm(self):
        self.each(lambda j, k: re.sub(r"(?m)^ +ATMOS_AUTH_REALM: .*\n", "", j, count=1), "step env keys differ", DNS_TARGETS)
        self.each(lambda j, k: j.replace("          ATMOS_PROFILE: github\n", "          ATMOS_PROFILE: github\n"
                                         "          ATMOS_AUTH_REALM: x\n", 1), "step env keys differ", [k for k in TARGETS if k not in DNS_TARGETS])
        for bad in ("ci-${{ github.run_id }}", REALM.format("other"), "${{ github.job }}"):
            self.each(lambda j, k: re.sub(r"(?m)^( +ATMOS_AUTH_REALM: ).*$", lambda m: m.group(1) + bad, j, count=1),
                      "ATMOS_AUTH_REALM is not", DNS_TARGETS)
        # Two jobs with one realm: the drift job copies the plan job's.
        plan, drift_key = ("terraform-ci.yml", "plan"), ("drift-detection.yml", "detect-drift")
        drift = self.texts[drift_key[0]].replace(TARGETS[drift_key]["realm"], TARGETS[plan]["realm"], 1)
        self.assertEqual(shared_realms([self.texts[plan[0]], drift]), [TARGETS[plan]["realm"]])
        self.bad(drift_key, lambda t: drift, "ATMOS_AUTH_REALM is not")

    def test_negative_the_derive_component(self):
        plan = ("terraform-ci.yml", "plan")
        role_component = "          COMPONENT: ${{ matrix.component }}\n        run: python3"
        for new in ("          COMPONENT: ${{ inputs.component }}\n        run: python3", "          COMPONENT: x\n        run: python3",
                    "        run: python3"):
            self.bad(plan, lambda t, new=new: edit_job(t, plan, lambda j: j.replace(role_component, new, 1)), "COMPONENT on the role step")

        def add_component(j, k):
            head, rest = j.split("- id: role\n", 1)
            role, tail = rest.split("        run: python3", 1)
            role += "          COMPONENT: x\n" if "        env:\n" in role else "        env:\n          COMPONENT: x\n"
            return f"{head}- id: role\n{role}        run: python3{tail}"
        self.each(add_component, "COMPONENT on the role step", [k for k in DNS_TARGETS if k != plan])
        self.each(lambda j, k: j.replace("\n    env:\n", "\n    env:\n      COMPONENT: ${{ inputs.component }}\n", 1) if "\n    env:\n" in j
                  else j.replace("\n    steps:\n", "\n    env:\n      COMPONENT: ${{ inputs.component }}\n    steps:\n", 1),
                  "job- or workflow-level COMPONENT", DNS_TARGETS)

    def test_negative_dns_keys_assigned_in_run_text(self):
        for prefix in ("ATMOS_CI_DNS_ROLE_ARN=arn:aws:iam::1:role/x ", "ATMOS_AUTH_REALM=old "):
            self.each(lambda j, k: re.sub(r"(?m)^(\s*(?:run: )?)(atmos (?:terraform|workflow)\b|bash workflows/\S*deploy-component\.sh)",
                                          lambda m: m.group(1) + prefix + m.group(2), j, count=1), "assigns an auth key or token", DNS_TARGETS)

    def test_workflow_calls_pass_the_identity_flag(self):
        workflow_calls = [k for k, v in TARGETS.items() if "atmos workflow" in code(self.texts[k[0]][slice(*job_span(self.texts[k[0]], k[1]))])]
        self.assertEqual(sorted(workflow_calls), [("disaster-recovery.yml", "disaster-recovery"), ("in-vpc.yml", "start")])
        self.each(lambda j, k: j.replace(f" {IDENTITY_FLAG}", "", 1), "--identity", workflow_calls)


if __name__ == "__main__":
    unittest.main()
