"""Tests for the in-VPC gating in the workflow files (stdlib only, text checks):
python3 -m unittest workflows/scripts/common/test_in_vpc_workflows.py

Owner decision (#343, C3): in-VPC jobs run on the default branch only (push,
workflow_dispatch, schedule); a pull request gets a ::notice:: and the CI gate
accepts the skipped plan-in-vpc. Owner decision 2026-11-29: both jobs assume the
apply role in every mode (plans refresh Helm releases whose state is in cluster
Secrets, which ci-plan's AmazonEKSViewPolicy can't read).
"""
import importlib.util
import pathlib
import re
import unittest

_spec = importlib.util.spec_from_file_location(
    "check_cluster_api_ci", pathlib.Path(__file__).with_name("check-cluster-api-ci.py"))
check_cluster_api_ci = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_cluster_api_ci)

WORKFLOWS = pathlib.Path(__file__).resolve().parents[3] / ".github/workflows"
MASTER_ONLY_IF = (
    "contains(fromJSON('[\"push\", \"workflow_dispatch\", \"schedule\"]'), github.event_name) &&\n"
    "      github.ref == format('refs/heads/{0}', github.event.repository.default_branch)"
)


def job(text: str, name: str) -> str:
    """The text of one top-level job of a workflow."""
    match = re.search(rf"^  {re.escape(name)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", text, re.MULTILINE | re.DOTALL)
    if not match:
        raise AssertionError(f"no job {name}")
    return match.group(1)


class InVpcWorkflowTest(unittest.TestCase):
    in_vpc = (WORKFLOWS / "in-vpc.yml").read_text()
    ci = (WORKFLOWS / "terraform-ci.yml").read_text()

    def test_both_jobs_run_on_the_default_branch_only(self):
        for name in ("start", "run"):
            body = job(self.in_vpc, name)
            self.assertIn(MASTER_ONLY_IF, body, name)
            self.assertNotIn("pull_request", body, name)
            self.assertNotIn("merge_group", body, name)

    def test_every_mode_assumes_the_apply_role(self):
        """start and run both derive --kind apply, for plan, drift and deploy alike: no role or state-access switch by mode."""
        self.assertNotIn("inputs.role", self.in_vpc)
        self.assertEqual(self.in_vpc.count("ci-apply-role-arn.py --kind apply"), 2)
        self.assertNotIn("--kind plan", self.in_vpc)
        self.assertNotIn("ROLE_KIND", self.in_vpc)
        self.assertNotIn("TFSTATE_ACCESS", self.in_vpc)

    def test_run_deletes_the_atmos_credentials_in_its_last_step_even_after_a_failure(self):
        """Defence in depth for a future reusable runner: the apply role's credentials must not outlive the job."""
        last = job(self.in_vpc, "run").split("\n      - ")[-1]
        self.assertTrue(last.startswith("name: Delete the Atmos credentials\n"), last)
        self.assertIn("        if: always()\n", last)
        self.assertIn('rm -rf "${ATMOS_XDG_CONFIG_HOME:-${XDG_CONFIG_HOME:-$HOME/.config}}/atmos"', last)
        self.assertNotRegex(last, r"(?m)^\s*(env|continue-on-error):")
        self.assertNotIn("secrets.", last)

    def test_plan_and_drift_never_lock_state_and_deploy_does_not_pass_lock_false(self):
        run = job(self.in_vpc, "run")
        deploy, plans = run.split("            plan|drift)\n", 1)
        self.assertNotIn("-lock=false", deploy)
        self.assertIn("-out=\"$planfile\" -lock=false", plans)
        self.assertEqual("".join(l for l in self.in_vpc.splitlines() if not l.lstrip().startswith("#")).count("-lock=false"), 1)

    def test_start_signs_in_through_the_pool_region_and_run_through_the_stack_region(self):
        """start calls the aws CLI, and a us-east-2 pool's group exists only in us-east-2: its region is the pool's,
        never a repository-wide default. run is stack-scoped: the derive step's region (an EU stack signs in in the EU)."""
        self.assertNotIn("vars.AWS_REGION", self.in_vpc)
        self.assertNotIn("aws-region:", self.in_vpc)
        self.assertIn("ATMOS_CI_REGION: ${{ inputs.region }}", job(self.in_vpc, "start"))
        self.assertIn("ATMOS_CI_REGION: ${{ steps.role.outputs.region }}", job(self.in_vpc, "run"))
        self.assertNotIn("inputs.region", job(self.in_vpc, "run"))

    GUARD = 'if [ "$POOL_REGION" != "$STACK_REGION" ]; then'

    def test_start_refuses_a_pool_outside_the_stack_region(self):
        """The pool must live in its stack's region (GDPR placement): the start job compares inputs.region with the
        derive step's region before any sign-in, and fails with an ::error::."""
        start = job(self.in_vpc, "start")
        for fragment in ("POOL_REGION: ${{ inputs.region }}", "STACK_REGION: ${{ steps.role.outputs.region }}", self.GUARD,
                         "::error::runner pool region $POOL_REGION differs from stack region $STACK_REGION", "(GDPR placement)"):
            self.assertIn(fragment, start)
        self.assertLess(start.index(self.GUARD), start.index("atmos workflow start-runner"))
        self.assertLess(start.index("ci-apply-role-arn.py"), start.index(self.GUARD))

    GUARD_STEP = "      - name: Check the pool is in the stack's region\n"

    def guard_step(self):
        start = job(self.in_vpc, "start")
        self.assertEqual(start.count(self.GUARD_STEP), 1, "the guard step is renamed, duplicated or gone")
        step = start.split(self.GUARD_STEP, 1)[1]
        return step.split("\n      - ", 1)[0]

    def test_the_region_guard_step_is_unconditional(self):
        """A step-level if: or continue-on-error: would let a pool in another region start a runner."""
        step = self.guard_step()
        self.assertNotRegex(step, r"(?m)^\s*if:")
        self.assertNotRegex(step, r"(?m)^\s*continue-on-error:")
        for bad in ("        if: false\n", "        continue-on-error: true\n"):
            self.assertRegex(bad + step, r"(?m)^\s*(if|continue-on-error):")

    def test_negative_the_region_guard_cannot_be_weakened(self):
        start = job(self.in_vpc, "start")
        for old, new in ((self.GUARD, 'if [ "$POOL_REGION" = "$STACK_REGION" ]; then'),
                         ("STACK_REGION: ${{ steps.role.outputs.region }}", "STACK_REGION: us-east-1"),
                         ("            exit 1\n", "            exit 0\n")):
            self.assertNotEqual(start.replace(old, new, 1), start)
            self.assertFalse(self.guard_intact(start.replace(old, new, 1)), old)
        self.assertTrue(self.guard_intact(start))

    def guard_intact(self, start):
        return (self.GUARD in start and "STACK_REGION: ${{ steps.role.outputs.region }}" in start
                and re.search(r"then\n\s*echo \"::error::[^\n]*\n\s*exit 1\n", start) is not None)

    def test_start_passes_the_identity_to_the_workflow(self):
        """atmos workflow does not hand ATMOS_IDENTITY to its shell steps (start-runner.sh calls aws)."""
        self.assertIn('atmos workflow start-runner -f ci-runners --identity "$ATMOS_IDENTITY"', job(self.in_vpc, "start"))

    def test_every_caller_passes_the_matrix_region(self):
        calls = 0
        for path in WORKFLOWS.glob("*.yml"):
            for call in re.findall(r"uses: \./\.github/workflows/in-vpc\.yml\n(.*?)(?=^  \S|\Z)",
                                   path.read_text(), re.M | re.S):
                calls += 1
                self.assertIn("region: ${{ matrix.region }}", call, path.name)
        self.assertEqual(calls, 4)

    def test_the_inline_matrix_builders_carry_the_pool_region(self):
        """terraform-cd.yml and drift-detection.yml build their in-VPC matrices inline from --pools."""
        for name in ("terraform-cd.yml", "drift-detection.yml"):
            text = (WORKFLOWS / name).read_text()
            entries = re.findall(r"in_vpc\.append\(\{(.*?)\}\)", text, re.S)
            self.assertTrue(entries, name)
            for entry in entries:
                self.assertIn('"region": pool["region"]', entry, name)

    def test_no_caller_passes_a_role_or_inherits_secrets(self):
        for path in WORKFLOWS.glob("*.yml"):
            text = path.read_text()
            for call in re.findall(r"uses: \./\.github/workflows/in-vpc\.yml\n(.*?)(?=^  \S|\Z)", text, re.M | re.S):
                self.assertNotIn("role:", call, path.name)
                self.assertNotIn("secrets: inherit", call, path.name)

    def test_plan_in_vpc_runs_on_a_push_to_the_default_branch_only(self):
        body = job(self.ci, "plan-in-vpc")
        condition = re.search(r"^    if: (.*)$", body, re.MULTILINE).group(1)
        self.assertTrue(condition.startswith(
            "${{ github.event_name == 'push' && github.ref == format('refs/heads/{0}', "
            "github.event.repository.default_branch) &&"), condition)
        self.assertNotIn("pull_request", condition)

    def test_pull_requests_get_the_notice_from_affected(self):
        body = job(self.ci, "affected")
        self.assertIn('"--event", os.environ["GITHUB_EVENT_NAME"]', body)
        self.assertIn("DEFAULT_BRANCH: ${{ github.event.repository.default_branch }}", body)
        self.assertIn("::notice title=In-VPC plans::", body)

    def test_the_gate_accepts_a_skipped_plan_in_vpc(self):
        body = job(self.ci, "gate")
        self.assertIn("plan-in-vpc", re.search(r"needs: \[(.*)\]", body).group(1))
        self.assertIn('.value.result != "skipped"', body)


class PoolDemandTest(unittest.TestCase):
    """At most IN_VPC_JOBS_PER_POOL in-VPC jobs want one pool at once: one per concurrency family."""

    def callers(self):
        """(workflow text, caller job text) for every job that calls in-vpc.yml."""
        for path in sorted(WORKFLOWS.glob("*.yml")):
            text = path.read_text()
            for match in re.finditer(r"^  ([A-Za-z0-9_-]+):\n", text, re.MULTILINE):
                body = job(text, match.group(1))
                if "uses: ./.github/workflows/in-vpc.yml" in body:
                    yield path.name, text, match.group(1), body

    def family(self, workflow, text, name, body):
        """A caller's concurrency family: its job group without the ${{ }} parts, else its workflow's group."""
        own = re.search(r"^    concurrency:\n      group: (.*)$", body, re.MULTILINE)
        if own:
            self.assertIn("${{ matrix.stack }}-${{ matrix.asg }}", own.group(1), f"{workflow} {name}: one group per pool")
            return re.sub(r"\$\{\{[^}]*\}\}", "", own.group(1)).rstrip("-")
        workflow_group = re.search(r"^concurrency:\n  group: (\S+)$", text, re.MULTILINE)
        self.assertIsNotNone(workflow_group, f"{workflow} {name} has no concurrency group")
        self.assertIn("max-parallel: 1", body, f"{workflow} {name}: one matrix entry at a time")
        return workflow_group.group(1)

    def test_the_concurrency_families_match_the_check_constant(self):
        families = {self.family(*caller) for caller in self.callers()}
        self.assertEqual(families, {"terraform-cd-main", "in-vpc-plan", "in-vpc-drift"})
        self.assertEqual(len(families), check_cluster_api_ci.IN_VPC_JOBS_PER_POOL)

    def test_plans_cancel_superseded_runs_and_drift_waits(self):
        callers = {name: body for _, _, name, body in self.callers()}
        self.assertIn("cancel-in-progress: true", callers["plan-in-vpc"])
        self.assertIn("cancel-in-progress: false", callers["drift-in-vpc"])


if __name__ == "__main__":
    unittest.main()
