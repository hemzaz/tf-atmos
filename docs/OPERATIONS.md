# Operations

Bootstrap, deploy and run the stacks; the developer side is in the [README](../README.md).
Workflows shown with `-s <stack>` take the flag; those shown with `STACK=<stack>` read the
variable (or prompt).

## First-deploy inputs

The stacks hold placeholders. Replace them before any apply against a real account.

| Input | Where |
|-------|-------|
| Account IDs | `settings.account_map.full_account_map` in `stacks/orgs/fnx/_defaults.yaml`, the only place: Cloud Posse's core accounts `root` (management), `audit` (log archive), `security`, `network`, `identity` and `artifacts` (stacks: `fnx-ue1-root`, `fnx-ue1-security`, `fnx-ue1-audit`, `fnx-ue1-network`, `fnx-ue1-identity`, `fnx-ue1-artifacts`), and the workload accounts `dev`, `staging`, `prod`, `prod-eu` (the EU prod account, `fnx-ew1-prod` and its DR stack `fnx-ec1-prod`; GDPR keeps it apart from `prod`). `settings.static_account_map` repeats the map with `<tenant>-<account>` keys (`fnx-security`), the static `account_map` input of Cloud Posse components; its values are templates over `full_account_map`, so a new account needs a line in both. Each stage's `settings.environment.account_id` (`fnx-ew1-prod`'s and `fnx-ec1-prod`'s from `prod-eu`), `management_account_id`, the backend `access_roles` ARNs in `fnx-ue1-root` and `fnx-ew1-root` and every provider's `allowed_account_ids` are read from it, so that guard fails every real plan and apply until the map holds the real IDs. A new account is added here by hand (the stack scaffold covers existing accounts only); a shared (non-GDPR-only) one also goes in the EU unused-access analyzer's exclusion list (`unused_access_exclusion_account_names` of `access-analyzer/delegated-administrator-eu-unused-access`, `stacks/catalog/access-analyzer/delegated-administrator.yaml`), an all-GDPR one in the US list beside `prod-eu` (`check-data-residency.py` fails either list otherwise), and listing it replaces that analyzer (ForceNew `configuration`: its findings regenerate, archived status lost; see check 10). The emulator and fixture stacks keep the emulator's `000000000000` |
| AWS Organization ID | only to import an existing organization or OU (owner decision QE2), the `import_resource_id` of `aws-organization` (`o-...`) and of each `aws-organizational-unit/*` instance (`ou-...`) in `fnx-gbl-root` (`stacks/orgs/fnx/root/global-region.yaml`), null to create. Before applying an imported organization, follow the import runbook in `stacks/catalog/aws-organization/defaults.yaml`, and for its step 3 (the plan) run `atmos terraform plan aws-organization -s fnx-gbl-root -out=org.planfile`, then `atmos terraform show aws-organization -s fnx-gbl-root -json org.planfile | python3 workflows/scripts/common/check-organization-plan.py` from the repository root: it exits 1 if the plan would disable a trusted service or policy type the live organization has, or change `feature_set` other than the in-place `CONSOLIDATED_BILLING` -> `ALL` upgrade (every invited member account must accept that handshake before it completes), and apply only on exit 0 |
| Account emails | `account_email` of each `aws-account/*` instance in `fnx-gbl-root`: the account's root-user address, unique across all of AWS and never reusable after the account closes. The `aws+{{ .settings.context.tenant }}-<account>@example.com` placeholders keep those instances `metadata.enabled: false`; replace only the domain and keep the `{{ .settings.context.tenant }}` template in the local part; an imported account keeps its current address (a changed one forces a replacement, which `prevent_destroy` refuses) |
| Identity Center | enabled by hand (clickops: IAM Identity Center, Enable, an organization instance) in the management account in us-east-1, its home region (vars.region of `fnx-gbl-root`, the global-region mixin; owner decision OQ6): the `aws-identity-center` instance (`stacks/catalog/aws-identity-center/defaults.yaml`) reads it and fails at plan without one, and the preflight prints a notice while it is enabled. Not delegated to the identity account (Cloud Posse's README). us-east-1 is a documented data-residency exemption for workforce identity only: the directory holds staff names and emails, EU staff included, never customer data. The instance stays `metadata.enabled: false` until then, until every account it assigns has its real ID |
| SSO groups / IdP | the only human access to the accounts (Cloud Posse's model: no workload `iam` instance creates a cross-account operator role); the built-in Identity Center directory (owner decision OQ4): the instance creates Cloud Posse's groups `Managers`, `DevOps`, `Developers` and `BillingAdmin` (`groups`); add their members in Identity Center. Who gets which permission set in which account is `account_assignments` in the catalog file. An external IdP instead: its groups go in `idp_groups`, synced by SCIM |
| SSO start URL | the AWS access portal URL Identity Center shows once enabled (`https://d-<directory id>.awsapps.com/start`), where `atmos login` signs people in: `start_url` of the `fnx-sso` provider in `atmos.yaml` `auth`, the only place. The preflight fails a non-root stack's deploy while it is the `d-0000000000` placeholder (the root stacks deploy with management-account credentials, before Identity Center exists) |
| Cognito feature plan | `user_pool_tier: PLUS` with `advanced_security_mode: ENFORCED` in `stacks/catalog/cognito/defaults.yaml`: PLUS is billed from the first monthly active user. `OFF` + `ESSENTIALS` per instance is the cheaper choice |
| Domains | `settings.environment.domain_name` in each stack's file (`stacks/orgs/fnx/<stage>/<region>.yaml`); every zone, record, certificate and API domain derives from it (the US apex `fnx.example.com` in `stacks/orgs/fnx/network/_defaults.yaml`, each US stage `<stage>.<apex>`; `fnx-ew1-prod`: the EU apex placeholder `fnx-eu.example.com`, also its `acm/main` certificate's names; `fnx-ec1-prod` repeats it, its DR standby serving the same apex). The EU apex is its own registered domain, never under the US one, delegated at its own registrar to `fnx-ew1-prod`'s `network/main` (see [Deploying a stack](#deploying-a-stack)) |
| Alert recipients | `alarm_email_subscriptions` on monitoring instances and the lists in each stack's file (`settings.environment.monitoring`, which `backup/main`'s `notification_emails`, `cost-optimization/main`'s budget and anomaly emails read; `fnx-ew1-prod`'s and `fnx-ec1-prod`'s are copies of `fnx-ue1-prod`'s `example.com` placeholders); each address must confirm its SNS subscription. GuardDuty, Security Hub and Inspector findings reach people only through each stack's `security-monitoring/main` topic, whose `security_email_subscriptions` is empty everywhere (a preflight notice per stack) |
| Budgets | `monthly_budget_limit` on each stack's `cost-optimization/main`, read from `settings.environment.monitoring.budget_monthly_limit` in the stack file (USD: dev 500, staging 2000, `fnx-ue1-prod` 10000; `fnx-ew1-prod` 10000, a placeholder copy of `fnx-ue1-prod`'s). Each budget counts the spend tagged with its stack's `Environment`; a prod primary's also counts its DR standby's (`budget_additional_environment_tags`: `fnx-ue1-prod` ue1+ue2, `fnx-ew1-prod` ew1+ec1, owner decision; lint `check-dr-pairs` fails a standby missing there), so the owner may raise those amounts |
| Cost-allocation tags | the `Environment` tag activated as a user-defined cost-allocation tag in the payer (management) account's Billing console (Cost allocation tags); until then every budget's `user:Environment$<tag>` filter matches no spend and no budget alerts |
| Lambda packages | the application repo that builds them, as `trusted_github_repos` plus `enabled: true` on `aws-iam-role/lambda-uploader`, set per stack in the stack file (off by default in `stacks/catalog/aws-iam-role/lambda-uploader.yaml`, imported by every nonprod and prod primary stack), then a first upload per function: see [Lambda packages](#lambda-packages). Until then every `lambda/*` instance is `metadata.enabled: false` |
| GitHub | default-branch protection, applied: PR required, linear history, no force-push, required check `CI gate` (the `terraform-ci.yml` job that reports on every PR and fails if any CI job failed). No tag ruleset guards `refs/tags/deployed/**`: on a personal repo GitHub Actions cannot be a ruleset bypass actor, and a ruleset without that bypass blocks `terraform-cd.yml`'s own tag moves. Add it once the repo moves to an organization |
| GitHub App | the self-hosted CI runners' just-in-time registration: a GitHub App installed on this repository (Administration read/write); its IDs in `settings.github_app` (`app_id`, `installation_id`; `0` until set) in `stacks/orgs/fnx/_defaults.yaml`; and, after each runner pool's first apply, its private key in that account's SSM, in the pool's region (`fnx-ew1-prod`'s: `prod-eu`, eu-west-1; `fnx-ec1-prod`'s: `prod-eu`, eu-central-1), at the pool's `.app_private_key_parameter_name`, encrypted with the pool's own key (`.app_key_kms_key_alias`): see `components/terraform/github-runners/README.md`. The repository is public: turn on Settings → Actions → General → "Require approval for all outside collaborators" |
| Deploy tags | one `deployed/<stack>` tag per stack: `git tag deployed/<stack> <sha> && git push origin deployed/<stack>` |
| EKS cluster admins | each account's Identity Center `AdministratorAccess`, by name (`aws_sso_permission_sets_rbac` in `stacks/catalog/eks/defaults.yaml`): nothing to fill in, but the set must be assigned in the account (the `aws-identity-center` instance, applied by `deploy-accounts`) before any `eks` plan of the stack, and the preflight fails an `eks` instance with a set while `aws-identity-center` is disabled; see [In-cluster components](#in-cluster-components). Other admin roles: `map_additional_iam_roles` in the stack's file, each also in its backend write role (`fnx-ew1-prod`'s and `fnx-ec1-prod`'s, in the `prod-eu` account: `backend/main`'s `access_roles.prod_write` `allowed_principal_arns` in `stacks/orgs/fnx/root/eu-west-1.yaml`, `fnx-ew1-root`) |
| Backend service images | `settings.environment.backend_service_images` in each stack's file (`eks-backend-services/main`): the release pipeline's `ghcr.io/fnx-platform/<service>:1.4.2` placeholders until it publishes real ones, flagged per stack and service; `fnx-ew1-prod`'s and `fnx-ec1-prod`'s are copies of `fnx-ue1-prod`'s |

Every workload `account_id` must differ from `management_account_id`. The stage split of state
access below holds only then: a workload stack in the management account puts its
`AdministratorAccess` apply role in the bucket's own account, where it reads and writes every
stage's state without going through the access roles.

**Preflight.** Run it before the first deploy, and again once the inputs are filled in:

```bash
atmos describe stacks --process-functions=false --format json \
  | python3 workflows/scripts/common/check-first-deploy-inputs.py [--stacks <stack>,...]
```

It reads the resolved stacks, so it checks each value wherever it is written. It fails on each of
the following, naming the stack, the key and the row above:

- a placeholder account ID (`123456789012`, `000000000000`), ARNs included;
- `o-xxxxxxxxxx` or an `ou-xxxx-xxxxxxxx` OU ID;
- an `example.com`/`.test` domain, alert address or account email;
- two `aws-account` instances with one `account_email` (case-insensitive; disabled instances too);
- an empty EKS admin role list;
- a backend service image still on the `ghcr.io/fnx-platform/<service>:1.4.2` placeholder;
- a placeholder (`0`) GitHub App ID or installation ID;
- a workload account equal to the management account;
- two stages sharing one account;
- an EU (GDPR-scoped) stack sharing an account with a US one (`prod-eu` equal to `prod`);
- an account map entry that is not 12 digits, or a stack whose map differs from the others';
- an Identity Center `account_assignments` key that is not in its `account_map` (fatal even in lint:
  the plan sweep stops at the Identity Center data source before the plan would);
- a core account (`root`, `audit`, `security`, `network`, `identity`, `artifacts`) shared with
  another core account, a workload account or a stack's `account_id` in another role's core account;
- a missing or placeholder core account, when a checked stack is a core account's own or deploys a
  component that reads them (`MAP_CONSUMERS` in the script: the identity and security
  components). Otherwise it is a notice, so the backend cold start and the accounts layer, which
  creates the core accounts, run before they exist ([Bootstrap order](#bootstrap-order)).

It prints the rows no file can settle (Cognito plan, Lambda packages, GitHub, deploy tags, the
GitHub App's key and outside-collaborator approval, cost-allocation tags) as notices, and per
stack its budget amount to confirm, an empty `security_email_subscriptions` and an enabled
Identity Center instance's home region. The `local` and `fixtures` stacks are exempt.
`bootstrap.yaml` runs it fatally for the stack being deployed (`backend-cold-start`,
`backend-only`, `full`) before any AWS call, and so do `deploy-accounts.yaml` and
`deploy-full-stack.yaml` (`deploy`, `deploy-kms`, `deploy-storage`, `deploy-security`,
`deploy-security-org`; the other
single-layer runs skip it), `apply-environment.yaml` (`apply`) and `security-hardening.yaml`
(`harden`). Resuming a workflow with `--from-step` past it skips it; the cold start
passes `--cold-start`, which makes a placeholder account in the backend's access-role principals a
notice (it applies none of them) and checks only the stack's `backend` instance, the one it applies:
a root stack's Config recorder and the org security services' delegations wait for the accounts
layer, and `deploy-security` checks them fatally. `atmos workflow lint` runs it with `--warn`: it
never fails, and prints the counts per row plus the first 10 findings (`--warn --all` prints
them all). It stands in for Cloud Posse's cold-start checks: there, `account-map` holds the
account IDs and the accounts layer is deployed and verified first
([deploy accounts](https://docs.cloudposse.com/layers/accounts/deploy-accounts/),
[aws-account-map](https://github.com/cloudposse-terraform-components/aws-account-map)).

## Bootstrap order

From the management account alone to deployed stacks: Cloud Posse's cold start, then its accounts
layer, then the account stacks. Management-account administrator credentials throughout, except in
the last step.

1. **The management account's ID** in `settings.account_map.full_account_map.root`
   (`stacks/orgs/fnx/_defaults.yaml`). The other entries stay placeholders until step 4.
2. **Backend cold start**: `atmos workflow backend-cold-start -f bootstrap`, then the same with
   `-s fnx-ew1-root`. Its preflight (`--cold-start`) needs only the management account's ID: the
   access roles' principals name accounts that do not exist yet, so the cold start does not apply
   them (`TFSTATE_COLD_START=true`, the backend's `access_role_principals_enabled`) and every
   access role trusts only you.
3. **Accounts layer**: after replacing each member account's `account_email` (see
   [First deploy inputs](#first-deploy-inputs), Account emails) and enabling the `fnx-gbl-root`
   instances, `atmos workflow deploy -f deploy-accounts` (`fnx-gbl-root`, whose state goes
   through the US backend's root role): the organization, its OUs, SCPs and member accounts (see
   [Deploying a stack](#deploying-a-stack), "The accounts layer"). To adopt existing ones instead of
   creating them, set the instances' import ids first (`stacks/catalog/aws-organization`,
   `aws-organizational-unit` and `aws-account` defaults say how, and which plans to review).
   Its last phase applies the management account's account-wide and us-east-1 settings; its
   eu-west-1 ones are `fnx-ew1-root`'s, from deploy-full-stack's iam layer:
   `atmos workflow deploy-iam -f deploy-full-stack -s fnx-ew1-root`.
   **Enable Identity Center in root** before its instance is enabled (its last phase,
   `identity-center`): by hand in the management account, us-east-1 (First-deploy inputs,
   Identity Center); it assigns the accounts this step creates, so it applies once their IDs are in
   the map (step 4), in a second `deploy-accounts` run.
4. **Account IDs**: copy each member account's ID, the `account_id` output of
   `atmos terraform output aws-account/<account> -s fnx-gbl-root`, into
   `full_account_map.<account>` (the instance suffix is the map key; `prod-eu` too), and merge it.
   The account map stays the reader contract (Cloud Posse's static map): nothing reads
   `fnx-gbl-root`'s state.
5. **Backend access roles**: `atmos workflow backend-only -f bootstrap`, and again with
   `-s fnx-ew1-root`. Its preflight is fatal and finds the real IDs now; the access roles gain the
   principals `access_roles` lists.
6. **Account stacks**, after Identity Center is applied (step 3's second `deploy-accounts` run),
   each as its account's auto-provisioned `AdministratorAccess` identity
   ([Signing in](#signing-in)): `-i fnx-<account>/AdministratorAccess` on each terraform command, or a
   profile's default (owner decision 2026-11-21; a workflow takes `--identity`). Every provider runs only in its stack's own
   account (`allowed_account_ids`), and the state backend trusts that set there (`core_write` for
   the core accounts, `write`/`prod_write` for the workload accounts; [State backend](#state-backend)).
   Each account's `OrganizationAccountAccessRole` stays trusted beside it until `backend-only` is
   re-run after the PR enabling `aws-identity-center` removes those entries. The core stacks
   (`atmos workflow deploy -f deploy-full-stack -s fnx-ue1-<core>`, whose preflight fails while a
   core account ID is a placeholder: their `aws-account-settings`, each account's trail and Config
   recorder, plus the log archive in `fnx-ue1-audit` and, with `-s fnx-ew1-audit`, the EU one;
   `fnx-ew1-security`'s recorder is its own collector and holds the EU Config aggregator, over the EU regions
   only: `prod-eu` and the shared root, audit and security accounts' EU recorders, which authorize it
   (`aggregator_authorization_region: eu-west-1`, `aws-config/main-core-region-eu`) while keeping their US home
   collector region, so they record no IAM; the US aggregator in `fnx-ue1-security` reads the US regions only.
   Both name their regions with the house `aggregator-regions_house.tf` (`aggregator_regions`): no EU region's
   Config data reaches the US aggregator, and no US data the EU one, owner 2026-11-13),
   then each workload stack's `atmos workflow full -f bootstrap -s <stack>` (a DR standby, `fnx-ue2-prod` or
   `fnx-ec1-prod`, or a lane only after its primary or stage stack: its CI roles trust that stack's OIDC
   provider, and `full` refuses it until the provider exists in the account)
   and [Deploying a stack](#deploying-a-stack), only after Identity Center is applied (step 3's
   second `deploy-accounts` run): every `eks` instance admits the account's `AdministratorAccess`
   by name and its plan fails until that set is assigned there, so the preflight fails a workload
   stack with an `eks` instance while `aws-identity-center` is disabled. Order the core stacks: `fnx-ue1-audit` first
   (its storage layer holds the buckets every trail and recorder delivers to), then the other
   `fnx-ue1-<core>` stacks and the management account's trail and recorder
   (`atmos workflow deploy-security -f deploy-full-stack -s fnx-ue1-root`; that layer also applies
   the root stacks' step-2 delegations of GuardDuty, Security Hub and Inspector, which depend on the
   same region's security stack's step 1, so each `deploy-security -s fnx-<r>-root` runs after
   `fnx-<r>-security`, and Access Analyzer's, once, in `fnx-ue1-root`), and only then the
   eu-west-1 ones (`-s fnx-ew1-audit`, `-s fnx-ew1-security`, and `deploy-security -s fnx-ew1-root`) and the
   DR-region ones (`-s fnx-ue2-security`, `-s fnx-ec1-security`, `deploy-security -s fnx-ue2-root` and
   `-s fnx-ec1-root`, E5c: recorders only, the ec1 ones delivering to the EU archive): a shared account's
   non-home recorder uses its US home stack's recorder role by name
   (`stacks/catalog/aws-config/main.yaml`, `main-core-region`), which no dependency can enforce
   (check-data-residency.py forbids an EU stack's dependency on a US one).
   The org security services (GuardDuty, Security Hub, Inspector; Cloud Posse's three steps) take
   **three passes per region** `<r>` (`ue1`, `ew1`, `ue2`, `ec1`), each after the previous one in the
   same region (`dependencies.components`; check-data-residency.py fails a step that depends on
   another region's):
   1. step 1, the security account: `atmos workflow deploy -f deploy-full-stack -s fnx-<r>-security`
      (its `security` layer: the detector and hub). The run reaches the `security-org` layer
      before step 2 exists: decline that layer at its confirm.
   2. step 2, the management account: `atmos workflow deploy-security -f deploy-full-stack -s fnx-<r>-root`
      (the delegations; the management account's own GuardDuty detector, which the house
      `management-member_house.tf` adds because GuardDuty cannot enable it as a member; its hub).
   3. step 3, the security account again: `atmos workflow deploy-security-org -f deploy-full-stack
      -s fnx-<r>-security` (`org-settings`: members, the management account included, and
      auto-enable; Inspector's stays `metadata.enabled: false`; and the Access Analyzer organization
      analyzers, which need `fnx-ue1-root`'s global delegation: run `ue1`'s passes first. The US security
      stacks depend on it; the EU ones cannot, check-data-residency.py forbidding an EU stack's
      dependency on a US one, so only this order holds it). Then the
      [first-apply checks](#deploying-a-stack) 8, 9 and 10.
   A new region's security stack (the scaffold's core profile) depends on that region's
   `fnx-<r>-root`, which is hand-written (the root stacks are not scaffolded): add it, with its
   `<svc>/root` instances, before step 2. Until it exists, check-data-residency.py prints a
   `WARNING ... which does not exist` on stderr for each step that names it and still passes.

**An imported account without `OrganizationAccountAccessRole`.** Organizations creates that role
only in the accounts it creates; an account that joined by invitation has none, so step 6 and the
backend's trust have no way in. Before step 6, in that account (its root user or an existing
administrator), create the role as AWS documents it: name `OrganizationAccountAccessRole`, trusting
the management account (`arn:aws:iam::<management account>:root`), with `AdministratorAccess`. Same
name, so the backend's trust, the E3c `security-services` SCP exception and these steps need no
change.

## State backend

Two backends, each a bucket in the management account with native S3 lockfiles
(`use_lockfile: true`, no DynamoDB) and a read-only replica: the US one, for every stack but the
EU ones, and the EU one (next paragraph). The US bucket, `fnx-terraform-state`
(`settings.tfstate.bucket`), is `backend/main` in `fnx-ue1-root`
(`settings.tfstate.stack`, which the CI roles, `aws-iam-role/ci-plan` and `ci-apply`, depend on), and every US stack's
backend (`stacks/orgs/fnx/_defaults.yaml`) assumes one of its access roles, so it is created first,
with management-account administrator credentials. The bucket lives in one region,
`settings.tfstate.region` (`us-east-1`), and every US stack's backend uses it whatever the stack's
own region is, so a DR stack (`fnx-ue2-prod`) keeps its state here too. S3 replicates it to
`fnx-terraform-state-replica` in `settings.tfstate.replica_region` (`us-east-2`), encrypted with
the state key's multi-region replica (`backend/main`'s `s3_replication_enabled`; see
[State during a us-east-1 outage](#state-during-a-us-east-1-outage)).

The EU stacks keep their state in the EU (GDPR residency): `backend/main` in `fnx-ew1-root`
(`stacks/orgs/fnx/root/eu-west-1.yaml`, same management account), bucket
`fnx-ew1-terraform-state` in `eu-west-1`, replicated to `fnx-ew1-terraform-state-replica` in
`eu-central-1` on the EU state key's replica, roles `fnx-ew1-terraform-backend-*`. An EU stack
overrides all of `settings.tfstate` to point there (`stack: fnx-ew1-root`), so it too is created
first; `check-data-residency.py` fails one that names a non-EU region.
It holds prod state (`fnx-ew1-prod` and its DR stack `fnx-ec1-prod`, both in the `prod-eu`
account, whose state stays in `eu-west-1` as `fnx-ue2-prod`'s stays in `us-east-1`) and the EU core
stacks' (`fnx-ew1-audit`, `fnx-ew1-security`, `fnx-ec1-security`) and the management account's
`fnx-ec1-root`, so it has the `prod_read`, `prod_write`, `core_write`
and `root_write` roles: the prod roles trust those two stacks' CI roles and the `prod-eu` account's
`TerraformPlanAccess-Eu` / `AdministratorAccess`; `core_write` trusts the audit and security
accounts' `AdministratorAccess`; and, until Identity Center is applied, `prod_write` and
`core_write` trust the `prod-eu`, audit and security accounts' `OrganizationAccountAccessRole`.

The backend workflows default to `fnx-ue1-root`; `-s fnx-ew1-root` runs them on the EU backend
(the bucket and roles come from that stack's `settings.tfstate`):

```bash
atmos workflow backend-cold-start -f bootstrap   # once: apply with local state, then migrate it into the bucket
atmos workflow backend-only -f bootstrap         # later backend changes
atmos workflow verify -f bootstrap               # backend describe + outputs
atmos workflow backend-cold-start -f bootstrap -s fnx-ew1-root   # the EU backend (same for backend-only, verify)
atmos workflow apply -f apply-backend [-s fnx-ew1-root]          # plan + deploy, no preflight
```

An existing bucket must be imported first: see `components/terraform/backend/README.md`.

Every role also trusts the administrator who applied `backend/main`; the stack backend picks the
role from the stack's stage and `TFSTATE_ACCESS`, whoever runs it. Role names start with
`<role_prefix>` (`settings.tfstate.role_prefix`, `fnx-terraform-backend`); the CI roles
(`aws-iam-role/ci-plan`, `ci-apply`) are named `<tenant>-<settings.prefix>-<stage>-ci-plan`/`-apply` instead (the stack name plus `-ci-<kind>` on a stage stack).

| Role (`access_roles` key) | Access | Trusted |
|---------------------------|--------|---------|
| `<role_prefix>-read-role` (`read`) | read, dev/staging state | dev/staging CI plan roles; staging's `TerraformPlanAccess` |
| `<role_prefix>-role` (`write`) | read/write, dev/staging state | dev/staging CI apply roles; dev's `TerraformApplyAccess` and both accounts' `AdministratorAccess`, and their `OrganizationAccountAccessRole` until Identity Center is applied (step 6 of [Bootstrap order](#bootstrap-order)); like the apply roles, each reaches both stages' state |
| `<role_prefix>-prod-read-role` (`prod_read`) | read, prod state (US: `fnx-ue1-prod`, DR `fnx-ue2-prod`; EU: `fnx-ew1-prod`, DR `fnx-ec1-prod`) | the prod stacks' CI plan roles; the prod account's `TerraformPlanAccess-Prod` (EU: `prod-eu`'s `-Eu`) |
| `<role_prefix>-prod-role` (`prod_write`) | read/write, prod state | the prod stacks' CI apply roles; the prod account's `AdministratorAccess` (EU: `prod-eu`'s), and its `OrganizationAccountAccessRole` until Identity Center is applied |
| `<role_prefix>-core-role` (`core_write`) | read/write, the core stages' state (`fnx-ue1-audit`, `fnx-ue1-security`, `fnx-ue1-network`, `fnx-ue1-identity`, `fnx-ue1-artifacts`, `fnx-ue2-security`; EU: `fnx-ew1-audit`, `fnx-ew1-security`, `fnx-ec1-security`; read too, under `TFSTATE_ACCESS=read`) | no CI role; each core account's `AdministratorAccess`, and its `OrganizationAccountAccessRole` until Identity Center is applied |
| `<role_prefix>-root-role` (`root_write`) | read/write, the root stacks' own state (`fnx-ue1-root`, `fnx-gbl-root`, `fnx-ue2-root`; EU: `fnx-ew1-root`, `fnx-ec1-root`) | only the applying administrator |

Humans are Identity Center permission-set roles, trusted by their reserved-path pattern for one
account and one set (`arn:aws:iam::<account>:role/aws-reserved/sso.amazonaws.com/*AWSReservedSSO_<set>_*`):
the `TerraformPlanAccess*` sets on read roles only (`aws-identity-center`'s house
`policy-TerraformPlanAccess_override.tf` points them at the read roles), every other set on write
roles only, each Terraform set on the role its policy assumes, each in an account whose state that
role holds, and only a set that `account_assignments` assigns in that account; every write role
also trusts some assigned set, CI apply role or `OrganizationAccountAccessRole`
(`check-ci-state-roles.py`). `TerraformStateAccess*` is assigned and trusted nowhere. A human on a
Plan set reaches only read roles, so runs with `TFSTATE_ACCESS=read` and `-lock=false`, as the CI
plan jobs do: the stack backend then assumes the stage's read role.

- CI plans set `TFSTATE_ACCESS=read` and plan with `-lock=false`; deploys leave it unset.
- Trust is by role ARN, listed in `access_roles` in `stacks/orgs/fnx/root/us-east-1.yaml` (EU:
  `root/eu-west-1.yaml`). A new stack's
  `<tenant>-<environment>-<stage>-ci-plan`/`-apply` roles go there (`aws-iam-role/ci-plan` and `ci-apply`):
  the stack scaffold adds them ([Adding a stack](#adding-a-stack)), by hand otherwise; so does
  any operator role that runs Terraform against a stage. `check-ci-state-roles.py` (in
  `validate-all`) fails a CI role that its stage's read or write role, of the backend owning its
  state bucket, does not trust, or that may assume another role (`ci_backend_*_role_arn`).
- Each stack's state is an exact pattern pair on its stage's roles, `*/<stack>/*` and
  `*/<stack>-*` (`stacks/orgs/fnx/root/us-east-1.yaml`; EU: `root/eu-west-1.yaml`): a new stack's pair goes
  there before its first `init`; the stack scaffold adds it, by hand otherwise. `check-state-keys.py` (in `validate-all`) evaluates those patterns against
  every state key, requiring exactly its stage's roles to match it, and every backend region
  equal to `backend/main`'s.
  `s3:ListBucket` is bucket-wide, so every role sees key names across stages, never contents.
- The CI apply role (`aws-iam-role/ci-apply`, `AdministratorAccess`) trusts only the default-branch subject
  (`repo:<org>/<repo>:ref:refs/heads/<default branch>`). `terraform-cd.yml` uses no GitHub
  Environment: **every merge deploys, prod included, with no manual approval**. Default-branch
  protection is the gate. PR code gets only the dev/staging plan roles; prod is planned on push
  to master (`pull_request_plans_enabled: false` in `stacks/orgs/fnx/prod/_defaults.yaml`).

### State during a us-east-1 outage

The replica is read-only for every access role, write roles included: they may list it and read
their own stage's objects, never write, delete or lock. Its bucket policy also denies object
writes and deletes to every principal but the replication role. Point a run at it with
`TFSTATE_SOURCE=replica` (`stacks/orgs/fnx/_defaults.yaml` then renders bucket
`fnx-terraform-state-replica`, region us-east-2). Leave `TFSTATE_ACCESS` unset: the stage's usual
read/write role, the one operators and the CI apply roles assume, is read-only on the replica. The
read roles trust only the CI plan roles.

```bash
export TFSTATE_SOURCE=replica
atmos terraform init vpc/main -s fnx-ue2-prod -- -reconfigure       # the replica's backend
atmos terraform plan vpc/main -s fnx-ue2-prod -- -lock=false        # read-only: plan, output, show
atmos terraform output rds/main -s fnx-ue1-prod
```

What is safe and what is not:

- Safe: `plan -lock=false`, `output`, `show`, `state list`/`state pull`, and `!terraform.state`
  reads (`atmos describe component` with functions) for any stack.
- Not possible, by design: `apply`, `import`, `state push`/`rm`/`mv`, or a plan that takes a lock.
  The roles cannot write the replica, so the S3 backend fails on the `.tflock` it cannot create.
  An apply against a copy while the primary may come back would fork the state: the two buckets
  would disagree once us-east-1 returns, and replication would overwrite the replica's side.
- Lock files replicate like state. A `.tflock` copied while a run held the lock in us-east-1 may
  sit in the replica; `-lock=false` ignores it. Do not `force-unlock` against the replica.
- Replication is asynchronous (typically seconds; S3 gives no bound without Replication Time
  Control): the replica may miss the last writes before the outage.
- A component that has never been applied has no state to fork. One that must be applied during the
  outage (the DR stack's `eks-backend-services/main`) may apply with local state and be migrated
  into the bucket when it returns, the way the backend's own cold start does (`bootstrap.yaml`).
  Keep `TFSTATE_SOURCE=replica` exported for that deploy: its `!terraform.state` inputs then read
  the replica, while its own state stays local (no generated backend file):

  ```bash
  export TFSTATE_SOURCE=replica
  rm -f components/terraform/eks-backend-services/backend.tf.json   # no S3 backend: local state
  atmos terraform deploy eks-backend-services/main -s fnx-ue2-prod --auto-generate-backend-file=false
  # later, with the bucket back:
  unset TFSTATE_SOURCE
  atmos terraform init eks-backend-services/main -s fnx-ue2-prod --init-reconfigure=never -- -migrate-state -force-copy
  ```

  Keep the local `terraform.tfstate.d/` until the migration has run.
- The replica holds the state as of the outage. A component that the outage runbook changed by CLI
  (a promoted database, a moved cache primary) still shows its pre-outage outputs there, so an
  input read from it may be stale or null: set such an input literally, from the CLI's answer, on
  the branch that deploys.

- After the outage: unset `TFSTATE_SOURCE` and `init -reconfigure` again before any apply.
  Nothing is copied back: the primary bucket never stopped being the source of truth.

`dr-status` reports whether the bucket replicates and to where.

**EU: an eu-west-1 outage.** The EU stacks' state is in `fnx-ew1-root`'s bucket,
`fnx-ew1-terraform-state` in eu-west-1, which `backend/main` there replicates
(`s3_replication_enabled`) to `fnx-ew1-terraform-state-replica` in eu-central-1, the EU DR region.
Everything above holds for it: `TFSTATE_SOURCE=replica` renders that replica for `fnx-ew1-prod`
and `fnx-ec1-prod` (their `settings.tfstate.replica_region`), read-only for the
`fnx-ew1-terraform-backend-*` roles, and `eks-backend-services/main` applies with local state:

```bash
export TFSTATE_SOURCE=replica
atmos terraform init vpc/main -s fnx-ec1-prod -- -reconfigure       # fnx-ew1-terraform-state-replica, eu-central-1
atmos terraform output rds/main -s fnx-ew1-prod
```

The EU state never touches a US bucket or region, replica included (`check-data-residency.py`), and
a us-east-1 outage leaves the EU backend untouched. `dr-status` for `fnx-ew1-prod` reports the
EU bucket's replication.

## Repository variables

| Variable | Value |
|----------|-------|
| `AWS_PLAN_ROLE_ARN` | the "AWS is configured" switch: unset = AWS jobs skip. Any non-empty value enables them (by convention a `ci_plan_role_arn`); no job assumes it |

No role ARN or region is a variable. Every AWS job assumes its stack's own `aws-iam-role/ci-plan` or `ci-apply` role, in that stack's
account, derived by `workflows/scripts/common/ci-apply-role-arn.py` as
`arn:aws:iam::<settings.environment.account_id>:role/<tenant>-<settings.prefix>-<stage>-ci-<kind>` (the stack name plus `-ci-<kind>` on a stage stack; a lane stack puts the lane name in `settings.prefix`): `--kind plan`
for PR/master plans, drift and DR checks; `--kind apply` (default) for CD. This is Cloud Posse's
per-account planner/terraform role pair (`github-oidc-role`). `settings.environment.account_id`
already comes from the account map (Account IDs, above), so a new or changed account needs no
script change. `AWS_PROD_PLAN_ROLE_ARN` is gone; delete it from the repository.

**CI auth.** Every AWS workflow (`terraform-ci.yml` plan, `drift-detection.yml`,
`disaster-recovery.yml`, `terraform-cd.yml`, `in-vpc.yml`) signs in through Atmos auth, and none uses
`aws-actions/configure-aws-credentials`:
the job keeps `id-token: write`, and the one step that runs `atmos terraform` (or `atmos workflow`)
sets `ATMOS_PROFILE=github`, `ATMOS_IDENTITY=ci`, `ATMOS_CI_ROLE_ARN` (from the derive step; on
`pull_request` that step is PR-controlled too, so the trust policy is the boundary, see the Residual
risk in `terraform-ci.yml`) and `ATMOS_CI_REGION`. `profiles/github/atmos.yaml` turns the job's OIDC token into
that role (`github/oidc`, then `aws/assume-role`); the roles and their trust are unchanged. The four
keys (and the DNS identity's two, below) are never job- or workflow-level, and no `GITHUB_TOKEN` is on the plan step
(`test_ci_auth_workflows.py` pins both). An identity makes every `atmos` call in its step
authenticate, `describe` included: a few extra STS calls, harmless. Atmos mints a fresh session per
command and disables IMDS for the subprocess. `atmos workflow` does not pass `ATMOS_IDENTITY` to its shell steps,
so the DR workflow also gets `--identity "$ATMOS_IDENTITY"`.
The region is the stack's own `vars.region` (the derive step's `region` output), so an EU stack signs in
through an EU region; the one exception is `in-vpc.yml`'s `start` job, which uses its runner pool's
`vars.region` (`inputs.region`) because `start-runner.sh` calls the aws CLI against that pool's Auto Scaling
group; the job fails with an `::error::` if the pool's region differs from the stack's (the pool must live in
its stack's region, GDPR placement). The CD deploy and dispatch steps and the in-VPC `run` step also carry
`GITHUB_TOKEN` (Atmos Native CI commit statuses), on that step only. `terraform-cd.yml` derives the apply role
(`--kind apply`) for a deploy; a hosted dispatched `plan` derives the read-only plan role (`--kind plan`,
which trusts the default branch's sub), reads state with `TFSTATE_ACCESS=read` and plans with `-lock=false`,
as `terraform-ci.yml` does. `in-vpc.yml` derives the apply role (`--kind apply`) in every mode, `plan` and `drift`
included (see In-cluster components). `atmos workflow`
steps (`start-runner`, the DR checks) also pass `--identity "$ATMOS_IDENTITY"`.

**DNS identity (E4f).** A DNS consumer (`aws-dns-delegated`, a `dns` whose `aws.dns_account` uses a profile)
carries `auth.identities.dns-primary.required: true`, so Atmos also signs in the `dns-primary` identity
(the key `settings.dns.profile` names) as a secondary identity for its Terraform `profile`. In CI,
`profiles/github`'s `dns-primary` chains from `ci` into its stage's network role
`aws-iam-role/dns-<kind>-<stage>` in `settings.dns.stack`: `ATMOS_CI_DNS_ROLE_ARN`, the derive step's
`dns_arn`, of the job's own kind (a plan job gets the read-only `dns-plan-<stage>`, which only that stage account's
`*-ci-plan` roles can assume; CD's deploy gets `dns-apply-<stage>`). The derive emits it for `COMPONENT` set to a DNS consumer
(the `terraform-ci.yml` plan passes its matrix component, the CD dispatch its `component` input). Jobs that plan or deploy
whole stacks (drift, the CD deploy loop, a CD dispatch without a component) pass `--stack-dns`: `dns_arn` is then the
role of the stack's enabled DNS consumers, which share one stage and `settings.dns.stack`. Otherwise `dns_arn` is empty. Humans get
`dns-primary` from the `managers` and `devops` profiles (`DNSRecordAdministratorAccess` in `<tenant>-network`).
Atmos treats a failed secondary sign-in as non-fatal, and Terraform would then use any `[dns-primary]`
section left in Atmos' credentials file. Each signed step therefore also sets its own
`ATMOS_AUTH_REALM` (`<job>-<run id>-<attempt>-<matrix index>`), so those files start empty and a failed sign-in
fails the plan. The realm is per job (and matrix leg), not per step: within a job every step and loop
iteration shares it, and the stack and kind (so the role) are the same throughout. The plan, drift, DR and CD steps carry both keys
(`test_ci_auth_workflows.py` pins them): CD's deploy (`--kind apply --stack-dns`, realm `cd-deploy-…`) and dispatch
(the plan role for a plan, the apply role for a deploy, realm `cd-dispatch-…`). `in-vpc.yml` carries neither: no DNS
consumer runs in the cluster, so its persistent self-hosted runners never get a realm to clean up. DR derives without
`COMPONENT` or `--stack-dns` (its checks plan no DNS consumer). Errors:

- `WARN atmos-auth: Failed to authenticate additional identity (non-fatal) identity=dns-primary`, then Terraform's
  `Error: failed to get shared config profile, dns-primary`: the DNS role is missing or disabled, or
  `ATMOS_CI_DNS_ROLE_ARN` is unset (`assume_role is required in principal` in the WARN). Enable
  `aws-iam-role/dns-<kind>-<stage>` in `settings.dns.stack`, or give the derive step the job's `COMPONENT` (or `--stack-dns`).
  With the role missing or disabled, the derive step usually fails first: `<component>[, ...] need(s) aws-iam-role/dns-<kind>-<stage> in <stack>`.
- With the DNS ARN unset, Terraform can write a partial planfile (`-out`) before it exits 1. Go by the exit
  code, never by the file: the drift loop counts it as failed and never reads it.
- Humans: `Identity "dns-primary" is not configured` means the profile defines no `dns-primary`
  (`developers` has none); use `managers` or `devops`.

**First live check** (after the first deploy; nothing has run these jobs yet), in this order, stopping at
the first failure: (1) a `drift-detection.yml` `workflow_dispatch` of one dev stack (or the DR
`dr-status` dispatch), and a `terraform-cd.yml` `workflow_dispatch` with action `plan` of one dev
component, both signing in through Atmos auth (the CD dispatch plan uses the plan role), (2) a PR plan of a
dev component, (3) once E6b enables the DNS consumers: a managers `atmos login`, then
`atmos terraform plan aws-dns-delegated -s fnx-ue1-dev` (the name-only `dns-primary` permission set resolves
through Identity Center), then a PR plan of `aws-dns-delegated` in dev (`dns-primary` as `dns-plan-dev`),
(4) a CD run (a push to the default branch). A failure at the sign-in names the role ARN Atmos tried
(`Missing 'assume_role'` means `ATMOS_CI_ROLE_ARN` was empty). Humans can always apply through SSO
(`atmos login`); bootstrap never uses `ci`. Roll back by reverting the PR: the trust is identical,
so no AWS change is needed. CD and the in-VPC runners roll back the same way: revert the PR that moved
them (E4e3b) to restore `configure-aws-credentials`, with the same roles and no AWS change; reverting E4e also gives up
signing EU stacks in through EU regions (GDPR placement), as `configure-aws-credentials` used one repository-wide region.

## Adding a stack

A stage stack (`stacks/orgs/<tenant>/<stage>/<region>.yaml`, for an existing stage and account) comes
from the stack scaffold, `scaffolds/stack`. Pick its profile: `nonprod` (a dev or staging stack),
`prod-primary` (an account's prod primary, which creates its singletons), `standby` (a prod
primary's DR warm standby) or `core` (a core account's regional stack, like `fnx-ue1-security`, with
no instance of its own: its stage's `aws-account-settings` only). A global stack (`fnx-gbl-root`) is hand-written: the management account's is the
tenant's only one. Its prompts say what each answer sets. From the repository root:

```bash
atmos scaffold generate stack . --force        # prompts for the answers
make onboard ANSWERS=my-stack.env              # the same, from a key=value file (copy a scaffolds/stack-golden/*.env)
```

The `guard` hook refuses a stack that already exists and answers that disagree with the files they
name (stage defaults, region mixin, account, the DR pair, the account's singletons). After writing
it, `verify` resolves the stack and `wire` (`scripts/stack-wiring.py`) adds its state pattern pair and
CI role ARNs to the backend that owns its state (see [State backend](#state-backend)); a core stack
gets no CI role (the backend's core role holds its state): its pair joins `core_write`, once its
account is onboarded, that is once `core_write` trusts the account's `OrganizationAccountAccessRole`
(a reviewed hand edit with the account's first stack; the hook never adds a principal and otherwise
prints the edit to make). Still by hand:

- a new region first needs its `stacks/mixins/region/<region>.yaml`;
- apply `backend/main` in `fnx-ue1-root` (`fnx-ew1-root` for `prod-eu`) after the wiring, before
  the stack's first `init`;
- its CI roles are created by `atmos workflow full -f bootstrap` and its domain is delegated before
  `certificates`, both in [Deploying a stack](#deploying-a-stack).

## Signing in

Humans sign in through IAM Identity Center with Atmos auth (`atmos.yaml` `auth`, Cloud Posse's
Evolution 4). CI never does: it signs in with its OIDC token through the `github` profile
(`ATMOS_PROFILE=github`, the `ci` identity; see CI auth under Repository variables), never an Identity Center profile.

1. Once per machine, pick your group's profile (`profiles/<role>/atmos.yaml`: `managers`,
   `devops` or `developers`; each sets only a default identity):
   `export ATMOS_PROFILE=<role>` (in `~/.zshrc` or `~/.bashrc`).
2. `atmos login`: the AWS access portal sign-in (device flow, in a browser), with
   `ATMOS_PROFILE` cleared. It provisions one identity per permission set Identity Center assigns
   you, named `<account>/<permission set>` (`fnx-dev/TerraformApplyAccess`,
   `fnx-security/AdministratorAccess`), cached until the next login; `atmos auth list` shows them.
   Run it first: until then the profile's default names an identity that does not exist, and
   every auth and terraform command fails with `Identity "..." is not configured`
   (`atmos auth login` too).
3. `atmos terraform plan <component> -s <stack>` runs as the profile's default. Another account:
   `-i <account>/<set>`, e.g. a core stack as `fnx-<core>/AdministratorAccess`:
   `atmos terraform apply aws-account-settings -s fnx-ue1-security -i fnx-security/AdministratorAccess`.
   No profile defaults to the management account: a root stack is always explicit,
   `-i fnx-root/AdministratorAccess` (Managers). A workflow takes it as `--identity` (no `-i`): `atmos workflow deploy -f deploy-full-stack -s <stack> --identity <account>/<set>`. A stack in another
   account fails closed under the default: its provider refuses the account (`allowed_account_ids`).
   AWS CLI, kubectl: `atmos auth shell -i <account>/<set>`.

When the access portal session expires (Identity Center's session duration), the next command
fails to authenticate: run `atmos login` again. A permission set assigned since then appears only
after a new `atmos login`.

## Deploying a stack

After the backend: `atmos workflow full -f bootstrap -s <stack>` (IAM only: the GitHub OIDC provider and the CI
roles, the minimum for CD to take over) as the stack's account's `AdministratorAccess` ([Signing in](#signing-in), [Bootstrap order](#bootstrap-order)),
since no CI role exists yet; no stack sets a provider role, so every component runs as the caller. Then
`atmos workflow deploy -f deploy-full-stack -s <stack>`. It runs these layers in order, each
planned, confirmed, then applied from the saved plan. Each layer is also its own workflow
(`atmos workflow deploy-<layer> -f deploy-full-stack -s <stack>`):

`backend`, `iam`, `kms`, `storage`, `networking`, `connectivity`, `security`,
`security-monitoring`, `compute`, `platform`, `data`, `dns-apex`, `dns-zones`, `dns`,
`certificates`, `addons`, `services`, `regional-waf`, `monitoring`, `security-org` (the
GuardDuty, Security Hub and Inspector org settings, `vars.admin_delegated: true`: Cloud Posse's
step 3, after the root stack's delegation; and Access Analyzer's
`access-analyzer/delegated-administrator`, after `fnx-ue1-root`'s global delegation).

The selection of each layer is in `workflows/deploy-full-stack.yaml`. An instance that reads
another's state must be in a later layer; `check-deploy-layers.py` (validate-all) enforces that
and that every enabled instance is in exactly one layer.

**Security services first-apply checks** (GuardDuty, Security Hub, Inspector: Cloud Posse's three
steps, per region; none of this can be verified offline). Apply step 1 (the security stack's
`<service>/delegated-administrator`, `security` layer) before step 2 (the root stack's
`<service>/root`, the delegation), and step 3 (`org-settings`, `security-org` layer) last. Then:

1. Trusted access, once, from the management account (Organizations is not regional):
   `aws organizations list-aws-service-access-for-organization` lists the ServicePrincipals
   `guardduty.amazonaws.com`, `securityhub.amazonaws.com`, `inspector2.amazonaws.com` and
   `access-analyzer.amazonaws.com`.

In each operated region (`--region <r>`):

2. The delegated administrator is the security account: `aws guardduty
   list-organization-admin-accounts`, `aws securityhub list-organization-admin-accounts`,
   `aws inspector2 list-delegated-admin-accounts`.
3. The organization's GuardDuty features: `aws guardduty describe-organization-configuration
   --detector-id <security account's detector>` shows `S3_DATA_EVENTS`, `EKS_AUDIT_LOGS` and
   `EBS_MALWARE_PROTECTION` auto-enabled (`NEW`). Runtime monitoring, Lambda network logs and RDS
   login events are *unmanaged*, not disabled (Cloud Posse creates no resource for a false flag):
   read what they report and turn off by hand any the owner does not want; Terraform never will.
4. Each member's detector: `aws guardduty get-member-detectors --detector-id <admin detector>
   --account-ids <members>` (or `aws guardduty get-detector` in the member) lists the same
   features, ENABLED for the three managed ones. Step 3 adds every map account (but the
   security account) explicitly with CreateMembers (`awsutils_guardduty_organization_settings`).
   AWS applies the organization configuration to an existing account it adds that way, but Cloud
   Posse's `main.tf` creates the organization configuration (`NEW`) and its features only *after*
   the members (`depends_on`), and awsutils never calls CreateMembers again, so on step 3's first
   apply the members, the management account included, could keep the features off. The house
   `member-features_house.tf` closes that: one `aws_guardduty_member_detector_feature` per member and
   managed feature, `ENABLED`, applied after both (check 9 reads them). Security Hub's LOCAL
   `auto_enable` reaches only accounts that join later, but step 3's CreateMembers
   (`awsutils_security_hub_organization_settings`) adds the existing ones too, enabling Security Hub
   and the default standards where it was off (an account whose hub was already on keeps its own
   standards); Inspector's step 3 associates and enables each member explicitly.
5. Security Hub aggregation: `aws securityhub list-finding-aggregators --region us-east-1`, then
   `aws securityhub get-finding-aggregator --finding-aggregator-arn <arn> --region us-east-1`
   shows `RegionLinkingMode` `SPECIFIED_REGIONS` and `Regions` `[us-east-2]`;
   `list-finding-aggregators` is empty in the EU regions.
6. Residency, per region: `aws guardduty list-members --detector-id <admin detector id>
   --only-associated false` and `aws securityhub list-members --no-only-associated` (both default
   to associated members only, which would hide an invited but unassociated `prod-eu`) list no
   `prod-eu` in the US regions, and list it in eu-west-1/eu-central-1; check 9 adds the
   management account and Inspector.
7. Step 1 alone (the four `fnx-<region>-security` stacks' `aws-guardduty/delegated-administrator`
   and `aws-security-hub/delegated-administrator`), before step 2, in the security account, in
   each of the four regions (`--region <r>`):
   - `aws guardduty list-detectors --region <r>` returns one detector id; `aws guardduty
     get-detector --detector-id <id> --region <r>` shows `FindingPublishingFrequency`
     `FIFTEEN_MINUTES` and, in `Features[].Name`/`Status`, `S3_DATA_EVENTS`, `EKS_AUDIT_LOGS` and
     `EBS_MALWARE_PROTECTION` `ENABLED` (the others are unmanaged, check 3).
   - `aws securityhub get-enabled-standards --region <r>` lists exactly the `StandardsArn`s ending
     `aws-foundational-security-best-practices/v/1.0.0` and `cis-aws-foundations-benchmark/v/1.2.0`.
   - `aws securityhub list-enabled-products-for-import --region <r>` lists the product
     subscriptions Cloud Posse's step 1 creates (`product_subscriptions` default): `product/aws/`
     `guardduty`, `inspector`, `config` and `access-analyzer`. If the apply fails on an
     `aws_securityhub_product_subscription` with `ResourceConflictException` (the integration was
     already on), import it (ID `<product_arn>,<product_subscription_arn>`, the second from this
     list) with `atmos terraform import aws-security-hub/delegated-administrator -s <stack>
     'aws_securityhub_product_subscription.this["<key>"]' '<id>'` and apply again. `<key>` is the
     resource's `for_each` key (`product-subscriptions.tf`), not the product path: `guardduty`,
     `inspector`, `config` or `access_analyzer`.
   - The aggregator of check 5 exists in us-east-1 only.
8. Step 2 (the four `fnx-<region>-root` stacks' `aws-guardduty/root`, `aws-security-hub/root` and
   `aws-inspector2/root`, and `fnx-ue1-root`'s `access-analyzer/root`), from the management
   account, after step 1 and before step 3:
   - Once (Organizations is global): `aws organizations list-delegated-administrators
     --service-principal <principal>` returns the security account alone, for each of
     `guardduty.amazonaws.com`, `securityhub.amazonaws.com`, `inspector2.amazonaws.com` and
     `access-analyzer.amazonaws.com`; `aws iam get-role --role-name AWSServiceRoleForAccessAnalyzer`
     finds Access Analyzer's service-linked role.
   - In each of the four regions (`--region <r>`): `aws guardduty
     list-organization-admin-accounts --region <r>` and `aws securityhub
     list-organization-admin-accounts --region <r>` list the security account, `ENABLED` (GuardDuty
     `AdminStatus`, Security Hub `Status`), and `aws inspector2 get-delegated-admin-account --region <r>` names it with
     `relationshipStatus` `ENABLED`; `aws securityhub describe-hub --region <r>` succeeds in the
     management account (Cloud Posse's root step enables its hub, with the default standards), and
     `aws guardduty list-detectors --region <r>` there returns one detector id (the house
     `management-member_house.tf`: the management account must have GuardDuty enabled before step 3
     adds it as a member).
   - `aws organizations describe-resource-policy` shows the Security Hub resource policy, written by
     `fnx-ue1-root` alone (`root-organization-policy`).
   - If Access Analyzer's service-linked role already exists (the console or another tool created
     it), `fnx-ue1-root`'s `access-analyzer/root` apply fails with `InvalidInput ... has been taken`:
     import it with `atmos terraform import access-analyzer/root -s fnx-ue1-root
     'aws_iam_service_linked_role.access_analyzer[0]'
     'arn:aws:iam::<management account>:role/aws-service-role/access-analyzer.amazonaws.com/AWSServiceRoleForAccessAnalyzer'`
     and apply again.
9. Step 3 (the four `fnx-<region>-security` stacks' `aws-guardduty/org-settings` and
   `aws-security-hub/org-settings`, `security-org` layer, `deploy-security-org`), from the security
   account, after step 2, in each of the four regions (`--region <r>`):
   - `aws guardduty describe-organization-configuration --detector-id <id> --region <r>` (`<id>`:
     `aws guardduty list-detectors --region <r>`) shows `AutoEnableOrganizationMembers` `NEW` and,
     in `Features`, `S3_DATA_EVENTS`, `EKS_AUDIT_LOGS` and `EBS_MALWARE_PROTECTION` with `AutoEnable`
     `NEW`.
   - `aws guardduty get-member-detectors --detector-id <id> --account-ids <member ids> --region <r>`
     (at most 50 ids a call): every member's `Features[].Status` is `ENABLED` for `S3_DATA_EVENTS`,
     `EKS_AUDIT_LOGS` and `EBS_MALWARE_PROTECTION` (the house `member-features_house.tf`).
   - `aws guardduty list-members --detector-id <id> --only-associated false --region <r>` lists the
     management account (`RelationshipStatus` `Enabled`; owner 2026-11-14, unlike Cloud Posse) and
     every other map account but the security account; in us-east-1 and us-east-2 no `prod-eu`,
     in eu-west-1 and eu-central-1 `prod-eu` too.
   - `aws securityhub describe-organization-configuration --region <r>` shows `AutoEnable` `true`,
     `AutoEnableStandards` `DEFAULT` and `OrganizationConfiguration.ConfigurationType` `LOCAL`.
   - `aws securityhub list-members --no-only-associated --region <r>` lists the same accounts as
     GuardDuty's (`MemberStatus` `Enabled`): the management account present, `prod-eu` absent in
     the US regions and present in the EU ones.
   - `aws securityhub list-automation-rules --region <r>`: in us-east-2 and eu-central-1 the
     `standby-suppressions` rules (`Suppress IAM.1 (GLOBAL_IAM)` ...), which match every account,
     the management account included; in eu-west-1 the two `Suppress shared-accounts-*` rules,
     whose criteria (`aws securityhub batch-get-automation-rules --automation-rules-arns <arn>
     --region eu-west-1`, `Criteria.AwsAccountId`) name the shared accounts (the management account
     among them) and never `prod-eu`; in us-east-1 none (every account's home region).
   - `aws inspector2 describe-organization-configuration --region <r>` shows no `autoEnable` scan
     type `true` while `aws-inspector2/org-settings` stays `metadata.enabled: false` (owner OQ-IN);
     after turning it on it shows `ec2`, `ecr` and `lambda` `true`, and `aws
     inspector2 list-members --no-only-associated --region <r>` lists no `prod-eu` in the US regions.
   - If a member feature or member resource fails right after CreateMembers (`UnprocessedAccounts`,
     or a member not yet visible: AWS's eventual consistency), re-run `atmos workflow
     deploy-security-org -f deploy-full-stack -s fnx-<r>-security`; the second apply finds the members.
10. Access Analyzer (`access-analyzer/delegated-administrator`, `security-org` layer, after
    `fnx-ue1-root`'s `access-analyzer/root`; owner 2026-11-14, EU data stays in the EU), from the
    security account, and each account's own analyzer (`access-analyzer/account`, `security` layer):
    - `aws accessanalyzer list-analyzers --type ORGANIZATION --region <r>`: one analyzer
      (`ew1-security-access-analyzer-organization`, `ec1-...`; `status` `ACTIVE`) in eu-west-1 and
      eu-central-1, none in us-east-1 and us-east-2 (an externally trusted IAM role is reported in
      every region, and an organization analyzer cannot exclude an account, so a US one would hold
      `prod-eu`'s IAM findings).
    - `aws accessanalyzer list-analyzers --type ORGANIZATION_UNUSED_ACCESS --region <r>`: one
      analyzer in us-east-1 and one in eu-west-1, none in us-east-2 and eu-central-1 (IAM is global:
      one per residency).
    - Their exclusions: `aws accessanalyzer get-analyzer --analyzer-name
      ue1-security-access-analyzer-organization-unused-access --region us-east-1 --query
      'analyzer.configuration.unusedAccess.analysisRule.exclusions'` lists exactly `prod-eu`'s ID;
      the same for `ew1-security-access-analyzer-organization-unused-access` in eu-west-1 lists
      every shared account's ID but the security account's (AWS does not let the owner exclude
      itself; its IAM is analysed, and billed per role and user, in both unused-access analyzers).
    - US-region resources (S3, KMS, SQS, Lambda, Secrets Manager, ECR, ...) are analysed by each
      account's own ACCOUNT analyzer (E5c7b, owner 2026-11-18; the house `account-analyzer_house.tf`,
      `stacks/catalog/access-analyzer/account.yaml`): in each US stack, from that stack's account,
      `aws accessanalyzer list-analyzers --type ACCOUNT --region <r>` returns one analyzer,
      `<code>-<stage>-access-analyzer-account`, `status` `ACTIVE`: `fnx-ue1-{dev,staging,prod,root,audit,security,network,identity,artifacts}`
      in us-east-1 and `fnx-ue2-{prod,root,security}` in us-east-2. In an EU region it returns none
      (the EU organization analyzers cover every account there), and `prod-eu` has none in any
      region. check-data-residency.py fails a missing, duplicated or EU one. In the management
      account, both US root stacks' analyzers depend on `fnx-ue1-root`'s `access-analyzer/root`
      (its service-linked role; AWS would otherwise create the role with the first analyzer, and the
      root step's apply would fail as above), which check-data-residency.py requires. Within
      `fnx-ue1-root` the security layer applies them in dependency order; `fnx-ue2-root`'s
      `deploy-security` runs after `fnx-ue1-root`'s (the order above), as the US security stacks'
      delegated administrators do.

What step 1 makes sticky (settle before the first apply; changing it later means undoing the
organization side first): the delegated administrator (`fnx-security` for both services in all
four regions: moving it means disabling the delegation in every region, which disassociates every
member, then re-delegating and re-adding them); the Security Hub aggregation region (`us-east-1`:
an aggregator cannot move, it is deleted and recreated in the new region, re-linking the regions)
and its linking mode (`SPECIFIED_REGIONS` `[us-east-2]`, never an EU region: an EU region once
linked has had its findings copied to us-east-1); the hub's default-standards switch
(`default_standards_enabled`, `enable_default_standards` on `aws_securityhub_account`, ForceNew in
the AWS provider: changing it replaces the hub, so Security Hub is disabled and re-enabled in the
security account); and the detector's feature set (the same catalog flags become step 3's
organization configuration, auto-enabled in the members: turning a feature off later leaves it on
in every member enabled meanwhile). Step 2 adds the owner of the Organizations resource policy
(`fnx-ue1-root`'s `aws-security-hub/root`, the organization's only one: moving it means deleting
the policy there first, since a second writer would overwrite it) and the management account's
hub, enabled by `aws-security-hub/root` in the four root stacks with the same default-standards
switch (`enable_default_standards`, ForceNew: changing it replaces the management account's hub
in all four regions, disabling and re-enabling Security Hub there). Step 3 adds: GuardDuty's
`auto_enable_organization_members` (`NEW`; `ALL` would enrol every existing account, `prod-eu` in
the US regions included, so check-data-residency.py refuses it outside the EU) and the feature
auto-enable it sets; Security Hub's `LOCAL` configuration type (Cloud Posse hardcodes it; moving to
CENTRAL later means configuration policies and re-associating every account, and back to LOCAL means
disassociating them first) and its `auto_enable` with the default standards; and the member set
(the account maps: removing an account from a map disassociates it, deleting its member relationship,
and the management account, a member by owner decision 2026-11-14, keeps its own detector and hub
when it stops being one). Turning `management_account_member_enabled` off is ordered: apply step 3
(`deploy-security-org -s fnx-<r>-security`) first, which removes the management account from the
members, then the root step (`deploy-security -s fnx-<r>-root`), which destroys its GuardDuty detector;
the other order deletes a member's detector while it is still a member. The member features
(`member-features_house.tf`) are only dropped from state on removal: the features stay enabled.
Access Analyzer adds the delegation (`fnx-ue1-root`'s `access-analyzer/root`, global) and the
analyzers' placement and exclusions (an ACCOUNT analyzer's name and type are ForceNew too: renaming a
stack replaces its analyzer and regenerates its findings): an analyzer's `configuration` is ForceNew in the AWS provider,
so changing an unused-access exclusion list (`unused_access_exclusion_account_names`, a new account
in the map included) replaces that analyzer, which regenerates its findings and drops their
archived status.

**The accounts layer** (`fnx-gbl-root`: the organization, its OUs, SCPs and member accounts) has
its own workflow, run with management-account administrator credentials, never by CI:

```bash
atmos workflow deploy -f deploy-accounts      # fnx-gbl-root
```

Its phases, each planned, confirmed and applied from the saved plan, follow the state reads:
`org` (`aws-organization`), `ous` (`core`, `plat`), `ou-eu` (the `eu` OU and every SCP but
`region-eu`), `scp-eu`, `accounts` (`aws-account/*`, after the SCPs so no account lands in an OU
without its guardrails), `settings` (the management account's `aws-account-settings`),
`identity-center` (`aws-identity-center`, after the accounts it assigns). It runs the
first-deploy preflight on `fnx-gbl-root` first, and after planning the organization
`check-organization-plan.py`, which stops the run if the plan would disable a trusted service or
policy type the live organization has (an import with a shorter list in the stack), destroy it, or
change its feature set other than the in-place `CONSOLIDATED_BILLING` -> `ALL` upgrade. `check-deploy-layers.py` requires it to select every enabled instance of those root
modules and `deploy-full-stack.yaml` to select none.

**Who the `security-services` SCPs let disable what** (`stacks/catalog/aws-scp/defaults.yaml`,
once enabled). CloudTrail and Config (`DenyTrailConfigTampering`) and Access Analyzer
(`DenyAnalyzerTampering`): the OU's deploy roles in every account (`<stack>-ci-apply`,
`TerraformApplyAccess*`, `AdministratorAccess`; in core also `OrganizationAccountAccessRole`).
GuardDuty, Security Hub and Inspector (`DenyDetectorTampering`): in a workload account only
`AdministratorAccess`, the break-glass; in core the security account's deploy roles (which run the
delegated administrators) and `AdministratorAccess` in any account. The org configuration
(auto-enable) and member features may be changed only by the security account's deploy roles and,
as break-glass, `AdministratorAccess`. A member's detector or hub that needs a hand fix is fixed as
`AdministratorAccess` in that account. Nobody may create or change a role under `aws-reserved/`
(Identity Center's service-linked role, which SCPs do not bind, is the only writer there), and
only the deploy roles may change the CI roles or `OrganizationAccountAccessRole`. The
management account is never bound (the delegations' disable calls run there). Last resort, when
Identity Center is unavailable (no `AdministratorAccess` sign-in): from the management account,
detach `security-services-plat` or `-core` from its OU (`aws organizations detach-policy
--policy-id <p-...> --target-id <ou id>`, or edit it), repair, then re-attach it
(`atmos terraform apply aws-scp/security-services-<ou> -s fnx-gbl-root`) and confirm with
`aws organizations list-policies-for-target --target-id <ou id> --filter SERVICE_CONTROL_POLICY`.

**Before `certificates`: delegate the stack's domain.** ACM validates in `network/main`'s `main`
zone, so its domain must resolve, or validation times out after 45 minutes. The US domains follow
Cloud Posse's layout: the apex `fnx.example.com` is `fnx-ue1-network`'s `aws-dns-primary` zone
(signed and query-logged by its `network/primary`), and each stage's `<stage>.fnx.example.com`
(dev, staging, prod; `fnx-ue2-prod` serves prod's) is its `aws-dns-delegated` zone, which writes
its NS record into the apex itself through its stage's `aws-iam-role/dns-apply-<stage>` (CI plans
read through `dns-plan-<stage>`); the stage's
`network/main` signs and query-logs it and writes its DS record there. So deploy
`fnx-ue1-network` (layers `iam`, `dns-zones`, `dns`) before the stages, and the one owner step is
the apex at the registrar: NS to `aws-dns-primary`'s `zones` name servers
(`atmos terraform output aws-dns-primary -s fnx-ue1-network`). These instances are disabled while
the apex and the account IDs are placeholders: enable them in the PR that sets the real values,
the network stack's first (and its state-key pair, see its stack file), and in each stage move
`network/main`'s `main` zone to `external_zones` as `stacks/catalog/aws-dns-delegated/main.yaml`
shows; `check-domains.py` (validate-all) fails an enable that leaves a zone held twice, unsigned
or outside the delegation role. Until then each stage's `network/main` creates its zone and the
apex has no zone to delegate from. EU prod (`fnx-ew1-prod`) has its own apex, never under the US
domain: delegate it at its registrar to `fnx-ew1-prod`'s `network/main` `zone_name_servers.main`.
`services.<d>` delegation is wired by the stacks themselves.

**After `dns`: publish the DS record (owner step).** The US stacks sign their public zones with
DNSSEC (`dnssec_enabled`, `stacks/catalog/network/defaults.yaml`; off in `fnx-ew1-prod`, whose
key would sit in us-east-1). Signing alone changes nothing for resolvers; the chain of trust
starts at the parent. For the US apex, add the DS record from `network/primary`'s
`ds_records.apex` (`atmos terraform output network/primary -s fnx-ue1-network`) at the registrar
(key tag, algorithm 13, digest type 2, digest). Each stage's `network/main` writes its zone's DS
record into the apex itself (`parent_zone: apex`). `services.<d>` and `data.services.<d>` DS
records are wired by the stacks. Turning DNSSEC off is two deploys, or
validating resolvers stop resolving the zone: set `dnssec_ds_enabled: false` on the instances and
remove the registrar DS, deploy (`network/services`, then `network/main`), wait out the DS TTL,
then set `dnssec_enabled: false` and deploy again.

Other paths, once the instances they read have state:

```bash
atmos terraform deploy <component> -s <stack>                # one instance: plan + apply
atmos workflow apply -f apply-environment -s <stack>         # whole stack, one confirmation (not a first deploy)
atmos workflow deploy-app -f deploy-application -s <stack>   # secrets, Cognito, Lambda, ECS, API Gateway, monitoring
atmos workflow hot-deploy -f deploy-application -s <stack>   # Cognito, Lambda, API Gateway; no plan review
atmos workflow deploy -f deploy-template -s <stack>          # a stack template (stacks/catalog/templates/)
```

Template readiness follows `KNOWN_BROKEN_FIXTURES` in `workflows/scripts/common/fixtures.py`
(see [Template fixtures](#template-fixtures)): every template (`batch-processing`, `data-pipeline`,
`idp-platform`, `microservices-platform`, `serverless-api`, `web-application`) passes every check.

## In-cluster components

`eks-addons`, `external-secrets`, `eks-backend-services` and `alb-controller-ingress-group` talk to
the EKS API through the `kubernetes`/`helm` providers. Every cluster's endpoint is private
(`eks_public_access: false`), so GitHub-hosted runners cannot reach it. Their catalog defaults set
`settings.github.runner: in-vpc`, so CI runs them on the stack's self-hosted runners in the VPC
(`components/terraform/github-runners`):

- `.github/workflows/in-vpc.yml` is called once per (stack, runner label) for the plan on push to
  master (`terraform-ci.yml`), CD and dispatch (`terraform-cd.yml`, after the stack's hosted
  instances; `deployed/<stack>` moves only when both parts succeeded) and drift detection.
- **Master only, apply role only** (owner 2026-11-29): plans refresh Helm releases whose state is in
  cluster Secrets, and the plan role's `AmazonEKSViewPolicy` can't read Secrets. So every in-VPC job, in
  every mode (`plan`, `drift`, `deploy`), runs on the default branch with the stack's CI apply role, which
  trusts only master and is the cluster admin (hosted dispatched plans still use the plan role). A pull
  request that changes an in-cluster component gets a `::notice::` (no in-VPC plan). On master they are planned by the push plan
  (prod, like every prod plan), deployed by CD (whose log shows the plan it applies), and checked
  by drift detection; `workflow_dispatch` plans any stack's.
- Its first job starts one runner in the label's pool by executing the pool's +1 start policy
  (`atmos workflow start-runner -f ci-runners`; only the apply role may, on its stack's pools,
  `aws-iam-role/ci-apply`'s `StartRunners` statement). Its second job runs on the ephemeral runner that starts.
- The label is the stack's full id (its name, `{{ .atmos_stack }}`), or
  `settings.github.runner_label`. The `microservices-platform` template runs its own pool in its
  own VPC.
- The repository is public. The workflow skips these jobs for a fork's pull request, but a
  pull request controls workflow files, so the guard is on the runner: every pool's job-started
  hook fails, before its first step, any job that is not this repository's push,
  `workflow_dispatch`, schedule, `merge_group` or same-repository pull request (github-runners
  README, "Public repository"). Keep "Require approval for all outside collaborators" on
  (First-deploy inputs, GitHub App).
- Every runner serves master only. Every in-VPC job runs on the default branch, the apply roles
  that start runners trust only master's OIDC subject, and every pool sets
  `allowed_refs: [refs/heads/master]` (`catalog/github-runners/defaults`): the runner's
  job-started hook fails any other ref's job before its first step, even one that asks for a
  pool's label while a master job started the runner. `check-cluster-api-ci.py` fails a pool
  without `allowed_refs`.
- Demand per pool is bounded: CD (serialized by `terraform-cd-main`), one plan
  (`in-vpc-plan-<stack>-<asg>`) and one drift check (`in-vpc-drift-<stack>-<asg>`) at most, and
  every pool's `max_size` must be at least 3 (`check-cluster-api-ci.py`). A job that finds its
  pool full fails ("runner pool ... is full") rather than queueing for a runner that never starts
  (github-runners README, "Bounded demand").
- A refused job does not cost a runner: the instance powers off without lowering desired
  capacity and the pool launches a replacement for the next queued job, so jobs queued for a
  label cannot starve the master job that started the runner. Runners have no Auto Scaling
  permission: each leaves by deleting its own lease parameter, and the pool's `jit` function ends
  it (github-runners README).
- `check-cluster-api-ci.py` (validate-all) fails an in-vpc instance whose label has no runner
  pool, or whose clusters do not admit the pool's security group; a pool missing from its
  stack's `aws-iam-role/ci-apply` `StartRunners` statement; and an instance whose providers exec a command
  (`aws eks get-token`) without its tool in `dependencies.tools` (the atmos image has no aws CLI). An instance with
  `settings.github.actions_enabled: false` instead is left to an operator.

Break-glass, or before the runners exist: an operator applies them through the VPC with their own
role, a named cluster admin (the creator gets no implicit admin, and the CI apply role trusts only
GitHub OIDC on master):

1. The operator signs in with the stack account's Identity Center `AdministratorAccess` (groups
   `Managers`, `DevOps`). Nothing to paste: `stacks/catalog/eks/defaults.yaml` admits that set by
   name (`aws_sso_permission_sets_rbac`, `groups: ["system:masters"]`), so every `eks` instance's
   plan looks up the account's `AWSReservedSSO_AdministratorAccess_<hash>` role and gives it an
   `AmazonEKSClusterAdminPolicy` access entry; `backend/main`'s `access_roles.write` (dev/staging)
   or `.prod_write` (prod) already trusts the set by its pattern in
   `stacks/orgs/fnx/root/us-east-1.yaml` (EU stacks: `root/eu-west-1.yaml`), so it can write the
   stack's state. **Order:** the set must be assigned in the account before any `eks` plan of the
   stack, or that plan fails ("Could not find Role ARN for the AWS SSO permission set"): apply
   `deploy-accounts`' `identity-center` phase (`aws-identity-center`, `fnx-gbl-root`, whose
   `account_assignments` give `AdministratorAccess` in dev, staging, prod and prod-eu) before the
   workload stacks' `eks` instances. No state read links them, so `check-deploy-layers.py` cannot
   order them. Another admin role (full ARN, path kept) goes in `map_additional_iam_roles` on
   `eks/defaults` in the stack file and in that backend role. `check-cluster-api-ci.py` fails an
   admin role or set the backend role does not trust, and a set `account_assignments` does not
   assign in the stack's account.
2. On the laptop, in a shell with that set's credentials
   (`atmos auth shell -i fnx-<account>/AdministratorAccess`, e.g. `fnx-prod-eu` for `fnx-ew1-prod` and
   `fnx-ec1-prod`; [Signing in](#signing-in)), forward the endpoint through `ec2/bastion` (a private subnet of
   `vpc/main`; SSM agent via `enable_ssm`, the default, reaching SSM through the NAT gateway). Every
   `eks` instance admits the bastion's security group on 443 (`allowed_security_group_ids` in the
   `stacks/catalog/eks/` files); `eks/data` in `vpc/services` is reached over
   `network/vpc-peering`, whose CIDRs both vpcs' private NACLs admit
   (`private_network_acl_peer_cidr_blocks`). That relies on a private-only endpoint (public access
   off): public DNS then returns the private IPs, which is how the bastion in `vpc/main` resolves
   them; with public access on, public DNS returns public IPs. `check-cluster-api-ci.py` fails a
   private cluster with in-cluster instances and no such ingress, peering or NACL entry. Atmos,
   terraform and the credentials stay local:

   ```bash
   host=$(aws eks describe-cluster --name <cluster> --query cluster.endpoint --output text | sed 's|https://||')
   aws ssm start-session --target <bastion-instance-id> \
     --document-name AWS-StartPortForwardingSessionToRemoteHost \
     --parameters "host=$host,portNumber=443,localPortNumber=443"
   echo "127.0.0.1 $host" | sudo tee -a /etc/hosts   # remove when done
   ```

   The `kubernetes`/`helm` providers take `host` from `eks/<instance>`'s state and `aws eks
   get-token` for auth, so the hosts entry makes them connect to the forward under the real
   hostname: TLS verifies against the cluster CA with no provider or kubeconfig override. Local port
   443 may need root (Linux). One cluster at a time.
3. After `eks/<instance>` and each instance the component reads:

```bash
atmos terraform deploy <component> -s <stack>   # e.g. eks-addons/main, then eks-backend-services/main
atmos workflow deploy-addons -f deploy-full-stack -s <stack>   # or the layer: platform, addons, services
```

CD moving `deployed/<stack>` does not mean these were applied.

## Changing infrastructure

Normal path: a PR (CI plans and comments), then merge (CD deploys). A rename, module move or
`count`/`for_each` change gets a `moved {}` block next to the resource; `atmos terraform state mv`
is the fallback for moves configuration cannot express. A moved-only change must plan
`0 to add, 0 to change, 0 to destroy` in every stack. `moved` cannot help when there is no old
object: an inline attribute promoted to a resource, a `ForceNew` replacement, or an instance
switched to a different root module (import instead).

CD deploys the affected stacks' hosted instances one stack at a time in promotion order (dev,
staging, prod, each DR standby right after its primary) and stops at the first failure: the later
stacks wait for the next push, which deploys everything since their `deployed/<stack>` tag. The
[in-cluster components](#in-cluster-components) deploy after every stack's hosted instances, gated
the same way among themselves only, so a dev in-cluster failure does not stop prod's hosted
deploy. Each instance is planned,
the planfile checked, and that same planfile applied (`deploy-component.sh`; no plan is carried
from the PR). In a prod stack or DR standby, a plan that deletes or replaces a resource fails the
deploy before anything is applied, unless a commit being deployed (any commit since the stack's
tag) ends its message with one trailer per change, the address exactly as the plan prints it:
`Allow-Destroy: <component>/<stack>:<address>`, e.g.
`Allow-Destroy: s3-bucket/logs/fnx-ue1-prod:aws_s3_bucket.this["logs"]` (a bare address is not
accepted: Cloud Posse addresses repeat across components). A deposed object's delete (the leftover of a
failed create-before-destroy replace, which was itself gated) is applied with a warning only. Whether a plan changes anything is read from its JSON: with `ci.enabled` Atmos maps
`plan -detailed-exitcode`'s exit 2 to 0. On a squash merge, put the trailers at the end of the squash commit message.
Other stages only warn in the job summary. A dispatched deploy has neither guard: plan it first.

A renamed output or variable breaks its stacks silently: Atmos writes an undeclared var into the
varfile and Terraform drops it with a warning, and a `!terraform.state` read of a missing output
yields null. `check-dependencies.py` (validate-all) fails both, so rename the stack side in the
same PR.

### Template fixtures

Each `stacks/catalog/templates/<t>.yaml` has a never-deployed stack `fnx-ue1-fixtures-<name>`
(`stacks/orgs/fnx/fixtures/us-east-1/<name>.yaml`; short names, since templates put the environment
into length-limited AWS names), so lint, validate-all and `atmos sweep` check templates no real stack
imports. A fixture listed in `KNOWN_BROKEN_FIXTURES` (`workflows/scripts/common/fixtures.py`) has
the listed checks' failures printed as `KNOWN-BROKEN` without failing (`ALL` lists every check); a
template port PR removes its entry, which makes the fixture strict. `atmos sweep` skips a fixture whose
entry is `ALL` with one `SKIP` line, even when you name it on the command line (check-dependencies
still reports it); to sweep it, narrow the entry to the checks that still fail.

Templates ship non-prod values for their databases and caches and leave the prod ones to the
importing stack (each template's ENVIRONMENT-SPECIFIC OVERRIDES). `check-prod-protection.py` (in
`validate-all`) fails a stage `prod` rds instance that is not `environment: prod`,
Multi-AZ, deletion-protected (`deletion_protection`, `prevent_destroy`), without a final snapshot
or with under 7 days of backups, and a prod elasticache instance without failover across AZs (at
least 2 nodes) or with under 7 days of snapshots, and a prod cognito pool without
`deletion_protection`. Unset values count as the component's defaults.

## Lambda packages

Function code lives in an application repo, not here (the Cloud Posse aws-lambda model). The
contract:

1. In the stack's file, turn on `aws-iam-role/lambda-uploader` with the app repo
   (`vars: {enabled: true, trusted_github_repos: ["<org>/<app-repo>:<branch>"]}`; lint fails one
   without the other) and apply it. Its output `role.arn` (`<stack>-ci-lambda-uploader`) is the
   role the app's workflow assumes with GitHub OIDC from that branch only; the bucket is
   `<Environment>-lambda-artifacts-<account id>`. The role may put and read objects in that
   bucket and use `kms/main` through S3, nothing else (`check-prod-protection.py` holds it to
   that allow-list).
2. The app CI uploads each build to `<function_name>/<version>.zip` (`function_name` as in the
   instance's vars) as a conditional write: `aws s3api put-object --if-none-match '*'`, or the
   same header on `complete-multipart-upload` for a multipart upload. The role allows
   `s3:PutObject` only with `s3:if-none-match`, so released keys are immutable: re-uploading a
   released version fails (412, or AccessDenied without the header) by design; build a new version.
3. A PR here sets the instance's `settings.package_version` to `"<version>"`, quoted (an unquoted
   `1.10` is the YAML float `1.1`, and `check-lambda-packages.py` rejects it); the changed `s3_key`
   is what redeploys the function when CD applies the merge. Roll back by setting an earlier
   version.

First release of a function: upload, set `package_version`, set `metadata.enabled: true` on the
`lambda/*` instance, and restore its readers, each marked with a `disabled` comment:
apigateway/main's `/api` route and `apigateway/data` for `data-processor`, `monitoring/data`'s
dimensions for every function. The comments sit in the readers' catalog files
(`stacks/catalog/apigateway/{main,data,prod,main-standby}.yaml`,
`stacks/catalog/monitoring/{data,data-dev,data-prod}.yaml`). A catalog file is shared by its
importers: restoring a reader in one stack only takes that stack's own flavor. `check-lambda-packages.py`
(in `lint`) fails an enabled instance still on the `unreleased` placeholder, and an `aws-iam-role/lambda-uploader` whose
bucket name or KMS alias no longer matches the stack's `s3/lambda-artifacts` and `kms/main`.

Triggers come up with their function: `data-transformer` polls `sqs/data-transform` (staging,
prod; the queue deploys in the storage layer, before the function), which `data-processor` sends
to; `report-generator` (prod) runs daily at 06:00 UTC. Messages that fail 5 receives move to
`<Environment>-data-transform-dlq` (kept 14 days); after a fix, redrive them from the SQS console
or `aws sqs start-message-move-task --source-arn <dlq arn>`. A change to `data-transformer`'s
`timeout` needs the queue's `visibility_timeout_seconds` (6x timeout + 5) changed with it; both
are set in the stack file.

## Day-2 tasks

| Task | Command |
|------|---------|
| Drift (hourly in CI, [in-cluster components](#in-cluster-components) on the in-VPC runners; opens `drift` issues, below) | `atmos workflow drift-detection -f drift-detection -s <stack>` |
| Security scan | `atmos workflow security-scan -f lint` (fails on HIGH/CRITICAL); `security-scan-report -f lint` lists every finding without failing. No baselines: fix a finding or suppress it inline with a reason (`#checkov:skip=<ID>:<reason>` in the block, `#trivy:ignore:<ID> <reason>` above it); a checkov finding in a vendored file, which cannot be edited, gets a (file, check, reason) entry in `scripts/check-checkov-allowlist.py`, and an entry that matches nothing fails the gate |
| Security Hub findings | `atmos workflow security-audit -f security-hardening -s <stack>` |
| Compliance | `atmos workflow check -f compliance-check -s <stack>`; `report` writes `compliance-report.md` |
| Hardening | `STACK=<stack> atmos workflow harden -f security-hardening` (plans and applies those of `cloudtrail`, `aws-config` and, in a `<tenant>-<env>-security` stack, `aws-guardduty`/`aws-security-hub` `delegated-administrator` (step 1; it names `deploy-security-org` for the stack's `org-settings`, step 3, which needs the root stack's step 2 first); a member stack's detector and hub are the delegated administrator's, only reported), `harden-iam` (password policy) |
| Import a resource | `atmos workflow import -f import -s <stack>` |
| List / release locks | `STACK=<stack> atmos workflow list-locks -f state-operations`; `atmos workflow force-unlock -f state-operations -s <stack>` (only when nothing is running) |
| Rotate a Secrets Manager/Kubernetes certificate | `atmos workflow rotate -f rotate-certificate` (ACM certificates are Terraform-managed) |
| Destroy a stack / the backend | `atmos workflow destroy -f destroy-environment` / `-f destroy-backend`; both prompt for the stack name, do not pass `-s`. `destroy-environment` refuses fixture stacks and the audit stacks (the log archive and its Config key) |

Destroying the backend is irreversible: it deletes the bucket and every stack's state in it.

### Pinned versions: providers, the Atmos image, actions, toolchain tools

Dependabot (`.github/dependabot.yml`) opens weekly grouped PRs for the first three; each must pass
`CI gate`. `.github/CODEOWNERS` requests the owner's review on `.github/`, `iam`, `backend`, the
stack files and the security, compute and services catalogs (advisory until branch protection
requires code-owner review).

- **Providers.** Every root module commits a `.terraform.lock.hcl` for `linux_amd64` (CI),
  `darwin_arm64` and `darwin_amd64` (developer Macs), plus a
  `linux_arm64` hash nothing currently needs (kept to avoid re-locking every root), and
  every CI init runs with `-lockfile=readonly` (`TF_CLI_ARGS_init`, plus explicit flags in
  validate-all, `atmos sweep` and terraform-test), so an unlocked provider fails init.
  `atmos.yaml` sets `init.upgrade: never` for the same reason. After a `required_providers`
  change, or to take newer releases within the constraints:
  `atmos workflow providers-lock -f providers` (`UPGRADE=false` keeps the locked versions; a
  `COMPONENTS="kms vpc"` subset run defaults to `UPGRADE=false`, so add `UPGRADE=true` to take newer
  releases there), then commit the locks. A new major is a deliberate constraint change; Dependabot ignores majors.
- **Atmos image.** Every workflow runs `ghcr.io/cloudposse/atmos:<tag>@sha256:<digest>`, one
  literal repeated (there is no `vars` override: a digest needs a fixed tag). Dependabot bumps the
  copy in `.github/atmos-image/Dockerfile`; run `bash scripts/sync-atmos-image.sh` on its branch
  (the actionlint job fails until you do). By hand: put the new tag and the digest of its manifest
  index (`docker buildx imagetools inspect ghcr.io/cloudposse/atmos:<tag>`, or the ghcr registry
  API) in that Dockerfile and run the script; it also sets `atmos-version` in `emulator.yml`.
  Then, with that Atmos version installed, re-pin the stack manifest schema
  (`atmos stack schema schemas/atmos/atmos-manifest.json`) and commit it; the lint step
  `manifest-schema` fails in CI until the pin matches the image's Atmos.
  Raise `version.constraint` in `atmos.yaml` when the new version is required.
- **Actions.** `uses:` refs are commit SHAs with a version comment; Dependabot moves both.
- **Toolchain tools** (terraform, tflint, trivy, checkov, yq, aws-cli, jq, ...). Atmos gives each
  workflow and custom command only its own `dependencies.tools` (no repo-wide default it inherits;
  `.tool-versions` is a regenerated dev-shell file, not committed), so a pin repeats in every
  workflow (shared via a YAML anchor for the scanners), stack default, `terraform-ci.yml` install,
  `.pre-commit-config.yaml` and doc that names it. To bump one, change any copy and run `python3 scripts/check-tool-pins.py`: it lists every copy
  still on the old version (lint step `tool-pins`), then run lint and validate-all. The script also cross-checks each
  workflow's pins against `atmos describe workflows`, so it needs atmos on PATH, which `atmos workflow lint -f lint` provides. Neither
  Dependabot nor Renovate (not configured) reads `dependencies.tools`, so bumps are by hand.

Drift in CI is an issue, not a red run: `drift-detection.yml` opens one issue per drifted
`(stack, component)`, titled ``Drift Detected in `<stack>-<component>` `` and labelled `drift`
(Cloud Posse's drift-action shape), updates it with the latest plan summary and run link while the
drift lasts, and closes it (label `drift-recovered`) once a run plans the pair clean or no longer
plans it. A failed plan or a leg with no result fails the run and leaves the pair's issue as it is.
Upgrade path: Atmos Pro drift detection (`settings.pro.drift_detection`), which replaced Cloud
Posse's deprecated drift actions and adds drift history and remediation.

Drift fix: codify an intended manual change in the stack, then `atmos terraform deploy`; otherwise
re-apply; import resources created outside Terraform.

Bastion SSH keys are generated per instance and stored in Secrets Manager at
`ssh-key/<Environment>/<name>`. Read `private_key_openssh`, not `private_key_pem`:
`scripts/certificates/export-ssh-key.sh -r us-east-1 -s ssh-key/<Environment>/bastion -o bastion.key`.
The key is also in Terraform state.

## Releases

A release is a semver tag `vX.Y.Z` on master plus a GitHub release and a `CHANGELOG.md` entry,
generated from conventional commits: `fix:` bumps the patch, `feat:` the minor, `!`/`BREAKING
CHANGE:` the major. A tenant that consumes this repository pins a tag (vendoring, an Atmos remote
import or a fork base), never `master`; read the changelog's breaking changes before moving the pin.
Deploys do not use these tags: `terraform-cd.yml` deploys master per stack (`deployed/<stack>`).

`release.yml` (push to master, manual) runs release-please, which keeps one release PR open with
the next version and its changelog. Merge it like any PR to cut the release; master is the only
release branch. The first release is `v2.0.0` (`release-as` in `release-please-config.json`,
tags before it stop at v1.1.3). `release-as` is sticky: after v2.0.0 is tagged, remove it in a PR;
until then the job fails with `release-as is stale`.

Owner action: release-please opens its PR with a GitHub App token only (a `GITHUB_TOKEN` PR starts
no workflow, so `CI gate` would never report on it). Create a GitHub App with repository
permissions Contents and Pull requests (read and write), install it on this repository, and set
the repository variable `RELEASE_APP_CLIENT_ID` (the App's client ID) and secret
`RELEASE_APP_PRIVATE_KEY` (a private key it issues). Until the variable is set, releases are off:
the release job is skipped and the run summary says so.

## State restore and disaster recovery

The state bucket is versioned. List versions of a component's state:

```bash
STACK=<stack> COMPONENT_PREFIX=<component>/ atmos workflow recover-state -f disaster-recovery
```

Restoring a version needs **management-account administrator credentials**: by design no access
role has `s3:GetObjectVersion`. Run the `aws s3api copy-object --copy-source
"<bucket>/<key>?versionId=<id>"` command the workflow prints, then plan the component before
applying anything.

```bash
STACK=<stack> atmos workflow dr-status -f disaster-recovery          # readiness report
STACK=<stack> atmos workflow recover-database -f disaster-recovery   # RDS snapshots, PITR windows
```

### Disaster recovery

Prod only (owner decision Q5): `fnx-ue1-prod` (us-east-1) fails over to `fnx-ue2-prod` (us-east-2),
a warm standby in the same account. Dev and staging have no DR stack; they are rebuilt from Git.
What runs in `fnx-ue2-prod` while `fnx-ue1-prod` serves:

| Component | Warm state in `fnx-ue2-prod` | On failover |
|-----------|------------------------------|-------------|
| `vpc/main`, `aws-iam-role/ci-*`, `acm/main`, GuardDuty, Security Hub, Config, `backup/main` | full | nothing |
| KMS | `fnx-ue1-prod` `kms/main`'s multi-region replica, alias `ue2-main` (no `kms/main` here) | nothing |
| `rds/main` | cross-region read replica of `fnx-ue1-prod`'s (`replicate_source_db`), `db.r5.large` | promote (CLI) |
| `elasticache/main` | Global Datastore secondary, 2 nodes | promote (CLI) |
| `eks/main` | `workers` at 2 nodes, `monitoring`/`memory-optimized` at 0 | scale up (CLI) |
| `eks-backend-services/main` | `metadata.enabled: false` (`catalog/eks-backend-services/main-standby`) | deploy from `main-standby-failover` (step 6) |
| `secretsmanager/app`, `/infra` | not run: `fnx-ue1-prod`'s replicate every secret to us-east-2 on `ue2-main` (`replica_regions`), read there by `external-secrets/main` under the same names | nothing; a replica is read-only until `aws secretsmanager stop-replication-to-replica` (secretsmanager README) |
| `apigateway/main` | SECONDARY half of `api.<domain>`'s Route 53 failover pair | automatic |
| `rds/data`, `vpc/services`, `eks/data` | not run | restore `rds/data` from backup copies |
| `cognito/main` | its own pool, filled from `fnx-ue1-prod`'s by `lambda/cognito-user-migration` on each user's first sign-in or reset | nothing (see [Auth during failover](#auth-during-failover)) |

`backup/main` in `fnx-ue1-prod` copies every recovery point to `ue1-backup-replica` in us-east-2.
Readiness: `STACK=fnx-ue1-prod atmos workflow dr-status -f disaster-recovery` (it reports both
vaults and the state bucket's replication) and the same for `fnx-ue2-prod`. CD deploys
`fnx-ue2-prod` right after `fnx-ue1-prod`, whose state it reads (`kms/main`, `rds/main`,
`elasticache/main`, `network/main`, `aws-github-oidc-provider`): its `settings.dr.standby_of: fnx-ue1-prod` orders it
(`ci-stacks.py`), not the stack names. That order also validates `fnx-ue2-prod`'s `acm/main`
(`api.<domain>`): it writes no validation record (`process_domain_validation_options: false`) and
waits on the one `fnx-ue1-prod`'s `acm/main` writes for its `*.api.<domain>` SAN, the same CNAME
in one account. CD stops at the first failed stack, so if the primary's `acm/main` fails on a
first deploy, the standby is not deployed in that run: fix the primary and push again. Each region's `apigateway/main` health check has a
`HealthCheckStatus` alarm in us-east-1 on `ue1-main-alarms`. Both alarms and that topic live in
us-east-1 (Route 53 publishes health check metrics only there), so a us-east-1 outage silences
them; the DNS failover itself does not depend on them. The signal outside us-east-1 is
`fnx-ue2-prod`'s own API alarms (`apigateway/main` 5xx and latency, `create_performance_alarms`)
on its `ue2-main-alarms` topic in us-east-2: they fire when the failed-over traffic errors.

The EU pair is built the same way: `fnx-ew1-prod` (eu-west-1) fails over to `fnx-ec1-prod`
(eu-central-1), a warm standby in the same `prod-eu` account, so EU data never leaves the EU
(`check-data-residency.py`). Its state is in the EU backend (`fnx-ew1-root`, eu-west-1) and its
`settings.dr.standby_of: fnx-ew1-prod` has CD deploy it right after `fnx-ew1-prod`, whose state it
reads (`kms/main`, `aws-github-oidc-provider`, `acm/main`, `network/main`, `rds/main`, `elasticache/main`,
`cognito/main`). The table above holds for it with ec1 for ue2: the replica key is alias
`ec1-main`, `rds/main` replicates `fnx-ew1-prod`'s, `elasticache/main` is the secondary of
`fnx-ew1-prod`'s Global Datastore (`fnx-ew1-prod-cache`), `cognito/main` migrates users from
`fnx-ew1-prod`'s pool (its `dr-migration` client), `acm/main` waits on `fnx-ew1-prod`'s
`*.api.<EU apex>` validation record, `apigateway/main` is the SECONDARY of `api.<EU apex>`, and
`fnx-ew1-prod`'s `secretsmanager/app` and `/infra` replicate to eu-central-1 on `ec1-main`.
Neither EU stack has `rds/data`, `vpc/services` or `eks/data`; `fnx-ew1-prod`'s backups are copied
to `ew1-backup-replica` in eu-central-1 (never a US region).

Each primary names its DR region in `settings.dr.region` (`fnx-ue1-prod`: us-east-2,
`fnx-ew1-prod`: eu-central-1). The prod catalog files replicate `kms/main` and the secrets there and
copy `backup/main`'s recovery points there (`catalog/kms/main-prod`,
`catalog/secretsmanager/{app,infra}-prod`, `catalog/backup/main-prod`); a prod primary without it
fails to render, and lint (`dr-pair.py --lint`) fails one whose `settings.dr.region` is not its
standby's region or `kms/main`'s only replica region (with the standby's `<prefix>-main` alias
there), and one whose enabled `backup/main` does not copy its recovery points there
(`enable_cross_region_backup: true`, `replica_region` equal to `settings.dr.region`): the standby
restores `rds/data` from those copies. It is not `settings.tfstate.replica_region`, the state bucket's
replica. The same lint keeps failover step 6's `catalog/eks-backend-services/main-standby-failover`
equal to `main-standby` (imports and instance) except `metadata.enabled`, `database_name` and
`cluster_secret_store_name`, without `database_secret_arn`, and pins those values (`enabled` true
there and false in `main-standby`, the store `aws-secretsmanager`); fails it when its `database_name` is
not every primary's and standby's `rds/main` `db_name`; and fails a standby whose
`external-secrets/main` does not set `create_default_cluster_secret_store: true` (the store
`aws-secretsmanager` names).

The one part outside the EU is Route 53's health checking of `api.<EU apex>` (owner decision B5).
What sits in us-east-1 is configuration only, with no personal data and nothing persisted: the two
health checks, their `HealthCheckStatus` alarms (Route 53 publishes the metric only there) and,
per alarm, an EventBridge rule, its targets and their IAM role. No topic, key, email address,
archive or queue is there: the `apigateway` component has no input for one, and an EU alarm
action (`health_check_alarm_actions`, a us-east-1 topic) fails `check-data-residency.py`.
The checks call from eu-west-1, us-east-1 and ap-southeast-1: Route 53 needs three checker
regions and eu-west-1 is the only EU one (the EXEMPTIONS entries). Each alarm notifies nothing in
us-east-1; its rule relays the alarm's state changes to the default event bus of both EU regions
(`apigateway/main` `health_check_alarm_relay_regions`), where each stack's `monitoring/main`
(`receive_relayed_health_check_alarms`) delivers them to its topic, `ew1-main-alarms` and
`ec1-main-alarms`. So the PRIMARY's alarm still reaches `ec1-main-alarms` during an eu-west-1
outage, and a recipient subscribed to both topics gets each state change twice: intentional
redundancy (`fnx-ec1-prod` can get its own recipients once the real addresses land). As in the US, a us-east-1 outage silences both alarms, not the failover;
`fnx-ec1-prod`'s API alarms on `ec1-main-alarms` (eu-central-1) are the in-region signal.

AWS Budgets and Cost Explorer are global services hosted in us-east-1, so they keep no staff email
address for an EU stack (owner decision 2026-10-12, the relay's principle): `fnx-ew1-prod`'s
`cost-optimization/main` (`billing_notifications_sns_enabled`) has its budget and its anomaly
subscription notify its eu-west-1 `ew1-main-cost-alerts` topic, which holds the email
subscriptions (`cost_alert_emails`), so those services store only the topic ARN. Its key allows
them (`kms/main` `allow_billing_notifications`). `check-data-residency.py` fails a GDPR-scoped
`cost-optimization` instance that sets `budget_notification_emails` or
`cost_anomaly_notification_email`.

**EU first-apply checks.** None of these can be verified offline; run them once after the first
apply of `fnx-ew1-prod` and `fnx-ec1-prod`:

1. RDS events reach the KMS-encrypted alarm topic. The key's `AllowRdsEventsSNSTopics` statement
   keeps `aws:SourceAccount`, and whether `events.rds.amazonaws.com` sends it to KMS is
   unconfirmed. Reboot a DB instance (`aws rds reboot-db-instance --db-instance-identifier
   ew1-prod-main-db --region eu-west-1`) and confirm the notification reaches `ew1-main-alarms`'s
   subscribers. If it does not, drop `aws:SourceAccount` from that statement and keep the
   `kms:EncryptionContext:aws:sns:topicArn` scope.
2. The us-east-1 health check alarm reaches both EU topics through the relay:
   `aws cloudwatch set-alarm-state --region us-east-1 --alarm-name <ew1 health check alarm>
   --state-value ALARM --state-reason "relay test"`, then confirm delivery on `ew1-main-alarms`
   and `ec1-main-alarms`.
3. The billing SNS path delivers: `aws sns publish --region eu-west-1 --topic-arn <ew1-main-cost-alerts
   ARN> --message test` for the topic, and a test budget threshold (temporarily lower
   `monthly_budget_limit`) for Budgets' own publish through the key. Cost Anomaly Detection can't
   be triggered on demand: if CloudTrail shows a KMS `AccessDenied` for `costalerts.amazonaws.com`,
   or no anomaly alert ever arrives, drop `aws:SourceAccount` from `AllowCostAnomalyDetectionSNSTopics`
   and keep the `kms:EncryptionContext:aws:sns:topicArn` scope, as in check 1.

The failover, reconciliation and failback steps below are written with the US pair's names; the
EU pair runs the same steps with the names in [EU failover](#eu-failover). `dr-failover` and
`dr-failback` print each pair's own steps: `workflows/scripts/common/dr-pair.py` derives the
standby (the stack whose `settings.dr.standby_of` names `STACK`), its region and every resource
name from the stacks' config, and refuses any other stack (a standby, dev, staging) with the
reason. `dr-status` reports the DR region from the same config (`backup/main`'s
`replica_region`, else the standby's region): us-east-2 for the US pair, eu-central-1 for the EU
one; `DR_REGION` overrides it.

**Failover** (`STACK=fnx-ue1-prod atmos workflow dr-failover -f disaster-recovery` prints these
steps; operator only, never from CI). It is CLI-first: a us-east-1 outage takes the state bucket
with it, so nothing here needs Terraform. Terraform catches up after recovery (below).

1. Freeze CD: `gh workflow disable terraform-cd.yml`, and merge nothing until the reconciliation
   below. A merge would apply against a primary that is gone.
2. DNS fails over by itself: `api.<domain>` answers from us-east-2 once `fnx-ue1-prod`'s health
   check on its stage root fails three times (90 s); the health check alarm notifies. This is
   Route 53's data plane, which keeps running when its us-east-1 control plane does not. To check
   it, or to force it when us-east-1 answers but is unusable (the control plane must be up):

   ```bash
   aws route53 list-health-checks --query 'HealthChecks[].[Id,HealthCheckConfig.FullyQualifiedDomainName]'
   aws route53 get-health-check-status --health-check-id <ue1 id>
   aws route53 update-health-check --health-check-id <ue1 id> --inverted   # force us-east-1 unhealthy
   ```

3. Promote the database and give it its own master secret (the replica used the source's, whose
   secret is in us-east-1):

   ```bash
   aws rds promote-read-replica --db-instance-identifier ue2-prod-main-db --region us-east-2
   aws rds wait db-instance-available --db-instance-identifier ue2-prod-main-db --region us-east-2
   aws rds modify-db-instance --db-instance-identifier ue2-prod-main-db --region us-east-2 \
     --manage-master-user-password --master-user-secret-kms-key-id alias/ue2-main --apply-immediately
   ```

4. Promote the cache:

   ```bash
   aws elasticache describe-global-replication-groups --region us-east-2 \
     --query 'GlobalReplicationGroups[].GlobalReplicationGroupId'
   aws elasticache failover-global-replication-group --region us-east-2 \
     --global-replication-group-id <id> \
     --primary-region us-east-2 --primary-replication-group-id ue2-prod-cache
   ```

   If us-east-1 is too far gone for the failover to complete, detach the secondary instead; it
   becomes a standalone writable cache, and failback then rebuilds the pair (below):
   `aws elasticache disassociate-global-replication-group --region us-east-2
   --global-replication-group-id <id> --replication-group-id ue2-prod-cache
   --replication-group-region us-east-2`.
5. Scale the node groups to `fnx-ue1-prod`'s sizes (`workers` 3/6/12, `monitoring` 2/3/4,
   `memory-optimized` 2/3/6 as min/desired/max). The names carry a random suffix:

   ```bash
   aws eks list-nodegroups --cluster-name ue2-main --region us-east-2
   aws eks update-nodegroup-config --cluster-name ue2-main --region us-east-2 \
     --nodegroup-name <workers-...> --scaling-config minSize=3,desiredSize=6,maxSize=12
   ```

6. Deploy the in-cluster services, `eks-backend-services/main`, from inside the VPC
   ([In-cluster components](#in-cluster-components)). While warm it has no resources in
   `fnx-ue2-prod` (never applied, or destroyed by failback step 5), so it has no live state to
   fork: with the state bucket down it applies with local state, migrated after recovery, while
   its `!terraform.state` inputs read the bucket's us-east-2 replica
   ([State during a us-east-1 outage](#state-during-a-us-east-1-outage)). The replica holds the
   state from before the CLI steps, so on a branch, edit the stack file only
   (`stacks/orgs/fnx/prod/us-east-2.yaml`; the catalog files are shared with the
   other standby): switch its import `catalog/eks-backend-services/main-standby` to
   `catalog/eks-backend-services/main-standby-failover`, and set the database secret there. The
   file already has one `import:` list and one `components:` → `terraform:` map: edit the import
   line in place and add the `eks-backend-services/main` entry under the existing
   `components.terraform` (its compute section). Never paste a second `import:`, `components:` or
   `terraform:` key, because a duplicate key fails to parse:

   ```yaml
   # in import:, the compute line
     - catalog/eks-backend-services/main-standby-failover   # was catalog/eks-backend-services/main-standby

   # under the existing components: terraform:
       eks-backend-services/main:
         vars:
           database_secret_arn: "<the secret step 3 created>"
   ```

   The failover file is `main-standby` enabled, with literals where the replica's state is wrong
   for a promoted database, and no read of the primary's state:

   | Input | `main-standby` (from the replica) | `main-standby-failover` |
   |-------|-----------------------------------|-------------------------|
   | `metadata.enabled` | `false` | `true` (Atmos skips a disabled instance) |
   | `database_secret_arn` (`rds/main .password_secret_arn`) | null: the replica had no secret, and the validation rejects null | none: the stack file sets the secret step 3 created, `aws rds describe-db-instances --db-instance-identifier ue2-prod-main-db --region us-east-2 --query 'DBInstances[0].MasterUserSecret.SecretArn' --output text` (without it the plan stops at a required variable) |
   | `database_name` (`rds/main .instance_name`) | a replica's `db_name`, possibly null | `productionapp`, the promoted instance's (`fnx-ue1-prod`'s, `catalog/rds/prod`) |
   | `cluster_secret_store_name` (`external-secrets/main`) | its output, if it was applied while warm | `aws-secretsmanager` (its default store); if `external-secrets/main` was never applied, deploy it first the same way |
   | `database_endpoint`, `cluster_name`, `host`, `cluster_ca_certificate` | unchanged by the failover | the same reads |
   | `redis_host`, `redis_port`, `redis_secret_arn` (`elasticache/main`) | the secondary's own endpoint and AUTH secret (`redis-auth/ue2/...`), which promotion keeps | the same reads |

   ```bash
   export TFSTATE_SOURCE=replica          # !terraform.state reads go to the us-east-2 replica
   rm -f components/terraform/eks-backend-services/backend.tf.json
   atmos terraform deploy eks-backend-services/main -s fnx-ue2-prod --auto-generate-backend-file=false
   ```
7. Analytics, if needed: restore `rds/data` from `ue1-backup-replica` in us-east-2
   (`aws backup list-recovery-points-by-backup-vault --backup-vault-name ue1-backup-replica
   --region us-east-2`, then `aws backup start-restore-job`).
8. Auth needs no step while us-east-1's Cognito answers: users sign in again and are migrated
   ([Auth during failover](#auth-during-failover)). If it does not, import the users not yet in
   us-east-2 from the latest export (the bulk import there); they reset their password by email.
9. Verify: `curl -sf https://api.<domain>/` and
   `STACK=fnx-ue2-prod atmos workflow dr-status -f disaster-recovery`.

The standby runs below the primary's sizes (owner decision 2026-10-07). Step 5 restores the
node groups; the database (`db.r5.large`, the primary's is `db.r5.xlarge`) and the cache (2
nodes, the primary's 3) serve as they are, and are resized only if the load needs it (a
modify, not a replacement), in the standby's region:
`aws rds modify-db-instance --db-instance-identifier ue2-prod-main-db --db-instance-class db.r5.xlarge --apply-immediately --region us-east-2`,
`aws elasticache increase-replica-count --replication-group-id ue2-prod-cache --new-replica-count 2 --apply-immediately --region us-east-2`.
A resized database's `instance_class` joins reconciliation step 1 as a literal under `rds/main`
`vars` in the standby's stack file, and failback step 6 removes it before its `-replace` (the warm
one comes back from `catalog/rds/main-standby`); the cache's added replica stays out of Terraform (reconciliation
step 4) and failback step 7 removes it by CLI.

#### EU failover

`fnx-ew1-prod` (eu-west-1) fails over to `fnx-ec1-prod` (eu-central-1) with the steps above
(`STACK=fnx-ew1-prod atmos workflow dr-failover -f disaster-recovery`, and `dr-failback` the same),
reading each name in its EU form:

| In the steps | US pair | EU pair |
|--------------|---------|---------|
| Primary, standby | `fnx-ue1-prod`, `fnx-ue2-prod` | `fnx-ew1-prod`, `fnx-ec1-prod` |
| Regions | us-east-1, us-east-2 | eu-west-1, eu-central-1 |
| Health check (step 2) | `<ue1 id>`, alarm on `ue1-main-alarms` | `<ew1 id>`, alarm relayed to `ew1-main-alarms` and `ec1-main-alarms` |
| Database | `ue2-prod-main-db` (`ue1-prod-main-db`), key `alias/ue2-main` | `ec1-prod-main-db` (`ew1-prod-main-db`), key `alias/ec1-main` |
| Cache | `ue2-prod-cache` (`ue1-prod-cache`), `redis-auth/ue2/prod-cache` | `ec1-prod-cache` (`ew1-prod-cache`), `redis-auth/ec1/prod-cache` |
| Cluster | `ue2-main` | `ec1-main` |
| Step 6 stack file | `stacks/orgs/fnx/prod/us-east-2.yaml` | `stacks/orgs/fnx/prod/eu-central-1.yaml` |
| Failback 1.3 stack file | `stacks/orgs/fnx/prod/us-east-1.yaml` | `stacks/orgs/fnx/prod/eu-west-1.yaml` |
| State, its replica | `fnx-terraform-state` (us-east-1), `fnx-terraform-state-replica` (us-east-2) | `fnx-ew1-terraform-state` (eu-west-1), `fnx-ew1-terraform-state-replica` (eu-central-1) |
| Backup copies | `ue1-backup-replica` (us-east-2) | `ew1-backup-replica` (eu-central-1) |
| User migration, pools | `ue2-cognito-user-migration`; `<ue1 pool id>`, `<ue2 pool id>` | `ec1-cognito-user-migration`; `<ew1 pool id>`, `<ec1 pool id>` |
| Domain | `api.<domain>` | `api.<EU apex>` |

What differs beyond the names:

- **GDPR.** No step copies EU data, state or backups out of the EU: every database, cache,
  backup, state and Cognito command runs in eu-west-1 or eu-central-1. The one us-east-1
  interaction is Route 53 (step 2): its API and the health check alarms are there for every
  pair, and that is configuration and metadata only, no personal data. `dr-pair.py` refuses an
  EU pair whose standby, backup copy or state replica is outside the EU.
- **State (step 6).** An eu-west-1 outage takes `fnx-ew1-root`'s bucket with it;
  `TFSTATE_SOURCE=replica` reads `fnx-ew1-terraform-state-replica` in eu-central-1 instead (see
  [State during a us-east-1 outage](#state-during-a-us-east-1-outage), EU paragraph). The US
  state bucket and replica are never involved.
- **Step 6** for `fnx-ec1-prod`: `eks-backend-services/main` is `metadata.enabled: false` while
  warm (its database is a read-only replica until promoted). After steps 3 and 4, on a branch,
  switch `fnx-ec1-prod`'s stack file to `catalog/eks-backend-services/main-standby-failover` as
  above (the same file: `productionapp` and `aws-secretsmanager` hold for both pairs) and set
  `database_secret_arn` there from
  `aws rds describe-db-instances --db-instance-identifier ec1-prod-main-db --region eu-central-1
  --query 'DBInstances[0].MasterUserSecret.SecretArn' --output text`, then:

  ```bash
  export TFSTATE_SOURCE=replica          # !terraform.state reads go to the eu-central-1 replica
  rm -f components/terraform/eks-backend-services/backend.tf.json
  atmos terraform deploy eks-backend-services/main -s fnx-ec1-prod --auto-generate-backend-file=false
  ```

- **Step 7.** Neither EU stack has `rds/data`; any other recovery point is restored from
  `ew1-backup-replica` in eu-central-1, never from a US vault.
- **Warm sizes**, scaled as above with the EU names: `workers` 3/6/12, `monitoring` 2/3/4,
  `memory-optimized` 2/3/6 on `ec1-main`; `ec1-prod-main-db` to `db.r5.xlarge` and
  `ec1-prod-cache` to 3 nodes, in eu-central-1, if the load needs it.
- **Auth.** `ec1-cognito-user-migration` copies users from `fnx-ew1-prod`'s pool while eu-west-1's
  Cognito answers; during an eu-west-1 outage, bulk-import with `SRC=eu-west-1 DST=eu-central-1`
  ([Auth during failover](#auth-during-failover)): the export, `users.csv` and their bucket and key
  are in eu-central-1.
- **Reconcile and failback** as above with the EU names: the failback's literal
  `replicate_source_db` on `fnx-ew1-prod` (step 1.3: an `rds/main` entry under the existing
  `components.terraform` of `stacks/orgs/fnx/prod/eu-west-1.yaml`, not a second `components:` key) is
  `arn:aws:rds:eu-central-1:{{ .settings.environment.account_id }}:db:ec1-prod-main-db`; step 5
  destroys `eks-backend-services/main -s fnx-ec1-prod` in-VPC while `fnx-ec1-prod`'s stack file
  still imports `main-standby-failover`; reconciliation step 1 and failback step 6 switch
  `fnx-ec1-prod`'s stack file import between `catalog/rds/main-standby` and
  `catalog/rds/main-standby-promoted` (the read returns as `!terraform.state rds/main fnx-ew1-prod
  .instance_arn`, with the warm `db.r5.large`; CD stays off and nothing applies `fnx-ec1-prod`'s
  `rds/main` from master until that branch merges); step 7
  removes an added replica from `ec1-prod-cache` in eu-central-1.

#### Auth during failover

Written for the US pair; the EU pair is the same with `fnx-ew1-prod`/`fnx-ec1-prod`, eu-west-1/
eu-central-1 and `ec1-cognito-user-migration` ([EU failover](#eu-failover)). AWS has no cross-region user pools, so `fnx-ue2-prod` runs its own `cognito/main` (settings shared
with `fnx-ue1-prod`'s through `catalog/cognito/prod`), and its `apigateway/main` authorizer uses
that pool only (owner decision 2026-10-07). `/api`, the only authorized route, is disabled in both
regions today; the authorizer is wired for when it returns. On failover nothing is switched:

- A token issued by one pool is valid only at that region's authorizer: every user signs in again.
- A user the us-east-2 pool does not have yet is copied in by its user-migration trigger
  ([AWS](https://docs.aws.amazon.com/cognito/latest/developerguide/user-pool-lambda-migrate-user.html)),
  `ue2-cognito-user-migration`. On a password sign-in (`UserMigration_Authentication`) it checks the
  password against `fnx-ue1-prod`'s pool (`AdminInitiateAuth` with its `dr-migration` client) and
  returns the user's attributes; Cognito creates the user `RESET_REQUIRED` (never `CONFIRMED`), and
  only for a user with a verified email (the pool has no SMS, so a phone alone is refused). On a
  forgot-password (`UserMigration_ForgotPassword`) it reads the user (`AdminGetUser`), and Cognito
  sends the reset code to the verified email. Its role may call only those two actions, on that
  pool's ARN.
- The trigger runs only for a password sign-in (`ADMIN_USER_PASSWORD_AUTH` with the `api` client,
  which allows it in us-east-2 only) or a forgot-password, never for SRP: the backend signs in a
  user us-east-2 does not know with `AdminInitiateAuth` `ADMIN_USER_PASSWORD_AUTH` (on
  `UserNotFoundException` from SRP, retry that way).
- MFA is mandatory in both pools and TOTP secrets do not migrate. A `CONFIRMED` user would get
  `MFA_SETUP` on first sign-in, so anyone with only the password could enrol their own
  authenticator. A migrated user is therefore reset first: the first us-east-2 sign-in fails with
  `PasswordResetRequiredException`, the user finishes forgot-password with the code sent to the
  verified contact, and only then enrols an authenticator (`MFA_SETUP`). The app must handle
  `PasswordResetRequiredException` during failover (send the user to forgot-password).
- **The limit:** the trigger needs us-east-1's Cognito to answer. During a us-east-1 outage a user
  never migrated before it cannot sign in to us-east-2 until they are imported (below). Users
  migrated earlier and finished the reset and MFA enrolment sign in normally.
- A migrated user is a snapshot: a later password change, disable or attribute change in
  `fnx-ue1-prod`'s pool does not reach us-east-2. To
  re-sync one user, delete it in us-east-2 (`aws cognito-idp admin-delete-user --region us-east-2
  --user-pool-id <ue2 pool id> --username <email>`); the next sign-in migrates it again.

- During failover, and after each monthly export, reconcile: compare the us-east-2 users with the
  latest export (`users-export-<date>.json`: `Enabled`, `UserStatus`, absence) and run
  `aws cognito-idp admin-disable-user --region us-east-2` (or `admin-delete-user`) on any user
  whose `fnx-ue1-prod` copy is disabled, not `CONFIRMED`/`RESET_REQUIRED`, or gone: a migrated user
  is a snapshot and would otherwise keep working there.

Do not pre-migrate users with a shadow sign-in: each would sit in us-east-2 with no MFA device until
a reset. Compare the two pools' sizes monthly, with `dr-status`
(`<ue1 pool id>`/`<ue2 pool id>`: `cognito/main`'s `user_pool_id` output in each stack):

```bash
aws cognito-idp describe-user-pool --region us-east-1 --user-pool-id <ue1 pool id> --query 'UserPool.EstimatedNumberOfUsers'
aws cognito-idp describe-user-pool --region us-east-2 --user-pool-id <ue2 pool id> --query 'UserPool.EstimatedNumberOfUsers'
```

**Bulk import** (an operator step, before or during an outage) puts the users not yet migrated into
us-east-2 with a Cognito CSV import job
([AWS](https://docs.aws.amazon.com/cognito/latest/developerguide/cognito-user-pools-using-import-tool.html)).
Passwords cannot be exported: imported users are `RESET_REQUIRED` and reset by email before their
first sign-in, and an imported user no longer runs the trigger (it exists). So import during an
outage only, or for users who accept a reset. The export needs us-east-1's Cognito, so take it
monthly with the coverage check and keep it outside us-east-1 (it is personal data: encrypted
storage in us-east-2, access as for the database; the EU pair's in eu-central-1, never outside the EU):

```bash
set -o pipefail
# US pair. EU pair: SRC=eu-west-1 DST=eu-central-1, the <ew1>/<ec1> pool ids, and a bucket and
# key in eu-central-1: EU personal data never leaves the EU.
SRC=us-east-1; DST=us-east-2; SRC_POOL=<ue1 pool id>; DST_POOL=<ue2 pool id>
OBJ=s3://<bucket in DST>/<prefix>; KMS=<kms key id in DST>
EXPORT="$OBJ/users-export-$(date -u +%Y%m%d).json"
# 1. Export ($SRC healthy), streamed to an SSE-KMS object in $DST, never to a local file,
#    then check it holds the pool's users (the pool count is an estimate: expect a close match).
aws cognito-idp list-users --region "$SRC" --user-pool-id "$SRC_POOL" --output json |
  aws s3 cp - "$EXPORT" --sse aws:kms --sse-kms-key-id "$KMS" --region "$DST"
aws s3 cp "$EXPORT" - --region "$DST" | jq '.Users | length'
aws cognito-idp describe-user-pool --region "$SRC" --user-pool-id "$SRC_POOL" --query 'UserPool.EstimatedNumberOfUsers'
# 2. users.csv from the export, with the header $DST expects and only the users the Lambda would
#    migrate (enabled, CONFIRMED or RESET_REQUIRED), again straight to SSE-KMS S3.
HEADER=$(aws cognito-idp get-csv-header --region "$DST" --user-pool-id "$DST_POOL" --query CSVHeader --output text | tr '\t' ',')
aws s3 cp "$EXPORT" - --region "$DST" | jq -r --arg h "$HEADER" '
  ($h | split(",")) as $cols | $h,
  (.Users[] | select(.Enabled == true and (.UserStatus == "CONFIRMED" or .UserStatus == "RESET_REQUIRED"))
   | (.Attributes | map({(.Name): .Value}) | add) as $a
   | ($a + {"cognito:username": $a.email, "cognito:mfa_enabled": "false"}) as $row
   | [$cols[] | $row[.] // ""] | @csv)' |
  aws s3 cp - "$OBJ/users.csv" --sse aws:kms --sse-kms-key-id "$KMS" --region "$DST"
# 3. Import with a role that lets Cognito write the job's CloudWatch logs
#    (trust cognito-idp.amazonaws.com; logs:CreateLogGroup/CreateLogStream/DescribeLogStreams/PutLogEvents).
aws cognito-idp create-user-import-job --region "$DST" --user-pool-id "$DST_POOL" \
  --job-name "dr-$(date -u +%Y%m%d%H%M)" --cloud-watch-logs-role-arn <role arn>
# A presigned PUT needs a Content-Length (no chunked upload) and the header Cognito's URL is signed with.
aws s3 cp "$OBJ/users.csv" - --region "$DST" |
  curl -sf -X PUT --data-binary @- -H 'Content-Type:' -H 'x-amz-server-side-encryption: aws:kms' "<PreSignedUrl from above>"
aws cognito-idp start-user-import-job --region "$DST" --user-pool-id "$DST_POOL" --job-id <JobId>
aws cognito-idp describe-user-import-job --region "$DST" --user-pool-id "$DST_POOL" --job-id <JobId>
```

The bucket holds personal data: it needs SSE-KMS by default and a lifecycle expiry (no stack here
provides one yet, so create or pick it first).

Leave out users already in the standby's pool (`list-users` there): an existing username fails its row.

**Reconcile Terraform** once the state bucket answers again (us-east-2 still primary). Each PR's
plan is read before merging; re-enable CD for these merges only (`gh workflow enable
terraform-cd.yml`) or apply them from an operator machine:

1. `fnx-ue2-prod` `rds/main`: in its stack file, switch the import
   `catalog/rds/main-standby` to `catalog/rds/main-standby-promoted` (the same instance without
   the `replicate_source_db` read and its dependency on `fnx-ue1-prod`'s `rds/main`; never edit
   either catalog file, both DR pairs import them). A resized `instance_class` is set beside it,
   under `rds/main` `vars` in the stack file, as a literal (a new `rds/main` entry under the file's
   existing `components.terraform`, not a second `components:` key). The promotion plan check, before any
   Terraform promotion: `atmos terraform plan rds/main -s fnx-ue2-prod` must show
   `aws_db_instance.main` updated in place, never replaced (`-/+`). `db_name` and `username` force
   a replacement, so they must match the promoted instance: `db_name` is set equal to
   `fnx-ue1-prod`'s (`productionapp`) and both stacks use the component's default `username`. A
   replacement in the plan means stop, not apply.
2. `fnx-ue2-prod` `eks/main`: the node groups' `min_group_size`/`desired_group_size` to the sizes of
   step 5 (Terraform ignores `desired_size` drift, not `min_size`), set per group under
   `eks/main` `vars.node_groups` in the stack file (again an entry under the existing
   `components.terraform`); the shared `catalog/eks/main-standby` stays
   as it is.
3. `fnx-ue2-prod` `eks-backend-services/main`: keep step 6's `main-standby-failover` import and
   `database_secret_arn` (they now match `rds/main`'s reconciled outputs); migrate its local state
   into the bucket first if step 6 used one.
4. Apply neither stack's `elasticache/main` while the cache primary is in us-east-2:
   `fnx-ue1-prod`'s plan would replace the Global Datastore (its primary moved). Failback restores
   the pair first.
5. Leave `fnx-ue1-prod` alone until failback; its stale `rds/main` is replaced there.

**Failback** (`STACK=fnx-ue1-prod atmos workflow dr-failback -f disaster-recovery`), once
us-east-1 and the state bucket are healthy. `replicate_source_db` does not force a replacement in
the AWS provider, and AWS cannot turn a standalone instance into a replica, so each re-seed is an
explicit `-replace` from an operator, not a merge:

1. Re-seed `fnx-ue1-prod`'s database from us-east-2:
   1. Lift its deletion protection (the prod validation keeps it on in Terraform):
      `aws rds modify-db-instance --db-instance-identifier ue1-prod-main-db
      --no-deletion-protection --apply-immediately --region us-east-1`.
   2. The replacement deletes the old instance with a final snapshot of a fixed name,
      `ue1-prod-main-db-final-snapshot`, and fails if one exists from an earlier failback. Keep
      that one under a dated name, then delete it:

      ```bash
      SNAP=ue1-prod-main-db-final-snapshot; KEEP="$SNAP-$(date -u +%Y%m%d%H%M)"; R=us-east-1
      if aws rds describe-db-snapshots --db-snapshot-identifier "$SNAP" --region "$R" >/dev/null; then
        aws rds copy-db-snapshot --source-db-snapshot-identifier "$SNAP" \
          --target-db-snapshot-identifier "$KEEP" --copy-tags --region "$R"
        aws rds wait db-snapshot-available --db-snapshot-identifier "$KEEP" --region "$R"
        aws rds delete-db-snapshot --db-snapshot-identifier "$SNAP" --region "$R"
      fi   # DBSnapshotNotFound above: nothing to set aside
      ```

   3. On a branch, add an `rds/main` entry under the existing `components.terraform` of
      `fnx-ue1-prod`'s stack file, `stacks/orgs/fnx/prod/us-east-1.yaml` (not a second
      `components:` key; never to `catalog/rds/main-prod`, which both prod primaries import),
      whose `vars` set
      `replicate_source_db: "arn:aws:rds:us-east-2:{{ .settings.environment.account_id }}:db:ue2-prod-main-db"`
      (a literal ARN: a `!terraform.state` read of `fnx-ue2-prod` would invert the two stacks'
      deploy order). From that branch:
      `atmos terraform plan rds/main -s fnx-ue1-prod -- -replace=aws_db_instance.main` shows the
      replacement, then
      `atmos terraform apply rds/main -s fnx-ue1-prod -- -replace=aws_db_instance.main`. Merge the
      PR afterwards; CD then has nothing to change.
   4. Wait until `ReplicaLag` of `ue1-prod-main-db` (CloudWatch, `AWS/RDS`, us-east-1) is 0.
2. In a maintenance window, stop writes in us-east-2 (scale the backend deployments to 0), check
   the lag is 0, then promote `ue1-prod-main-db`: a PR removing that `rds/main` entry, with the
   promotion plan check above on `fnx-ue1-prod` (update in place only), merged and applied.
3. Move the cache primary back: `aws elasticache failover-global-replication-group --region
   us-east-1 --global-replication-group-id <id> --primary-region us-east-1
   --primary-replication-group-id ue1-prod-cache`. If failover step 4 detached the secondary, the
   pair is rebuilt instead: `fnx-ue1-prod`'s cache becomes a new Global Datastore primary
   (`atmos terraform apply elasticache/main -s fnx-ue1-prod`), and `fnx-ue2-prod`'s
   joins it again with `-replace=aws_elasticache_replication_group.main`.
4. Un-invert the health check if failover step 2 inverted it
   (`aws route53 update-health-check --health-check-id <ue1 id> --no-inverted`): DNS returns to
   us-east-1.
5. Remove the in-cluster services from `fnx-ue2-prod`, from inside the VPC
   ([In-cluster components](#in-cluster-components)), while its stack file still imports
   `catalog/eks-backend-services/main-standby-failover` (enabled: Atmos skips a disabled instance,
   so after step 7's switch back nothing would destroy them):
   `atmos terraform destroy eks-backend-services/main -s fnx-ue2-prod`. Its state is in the bucket
   (reconciliation step 3), and its reads go to the healthy bucket, so no `TFSTATE_SOURCE`.
6. Make `fnx-ue2-prod`'s database a replica of us-east-1 again, the same way as step 1: lift
   `ue2-prod-main-db`'s deletion protection (in us-east-2), set aside
   `ue2-prod-main-db-final-snapshot` if it exists, and on a branch switch its stack file's import
   `catalog/rds/main-standby-promoted` back to `catalog/rds/main-standby` (the
   `replicate_source_db` read of `fnx-ue1-prod` returns with it), removing the literal
   `instance_class` if failover resized it (the `-replace` creates the instance at the branch's
   class: the warm `db.r5.large`). From that branch,
   `atmos terraform apply rds/main -s fnx-ue2-prod -- -replace=aws_db_instance.main`; merge.
   Keep CD off and apply nothing for its `rds/main` from master until that branch merges: master
   still has the promoted import, and an apply from it would undo the re-seed.
7. Back to warm: a PR reverting, in `fnx-ue2-prod`'s stack file, reconciliation step 2 and
   failover step 6 (the import back to `catalog/eks-backend-services/main-standby`, disabled,
   `database_secret_arn` removed; step 5 destroyed what it deployed), and the desired sizes Terraform
   ignores by CLI (`update-nodegroup-config ... --scaling-config minSize=2,desiredSize=2,maxSize=12`
   for `workers`, `0/0/<max>` for the others). If failover added a cache replica, remove it
   (`aws elasticache decrease-replica-count --replication-group-id ue2-prod-cache
   --new-replica-count 1 --apply-immediately --region us-east-2`): back to the warm 2 nodes
   `num_cache_nodes` still holds.
8. Auth: once DNS is back on us-east-1, users sign in to `fnx-ue1-prod`'s pool again (us-east-2
   tokens are not valid there). Nothing flows back from us-east-2: a password a user changed or
   reset there is not us-east-1's, so they reset it again in us-east-1 (forgot-password), and a
   user an administrator created in us-east-2 is created again in us-east-1. List them with
   `aws cognito-idp list-users --region us-east-2 --user-pool-id <ue2 pool id> --filter
   'cognito:user_status = "RESET_REQUIRED"'` and by `UserCreateDate` after the failover. The
   us-east-2 users do not stay: delete the migrated ones (`admin-delete-user`), so stale passwords
   and statuses do not carry into the next failover; they migrate again then
   ([Auth during failover](#auth-during-failover)).
9. Re-enable CD: `gh workflow enable terraform-cd.yml`.

## Deploys green, does not serve

`cognito/main` has no users or identity provider, so `/api` rejects every request; `apigateway` `/` is a `MOCK`
liveness endpoint by design.

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `This repository requires Atmos >= 1.233.2` | Upgrade Atmos |
| `init` cannot assume `<role_prefix>-*-role` (`fnx-terraform-backend-*-role`) | Run `backend-cold-start`, or add the caller's role ARN to that stage's `access_roles` in `stacks/orgs/fnx/root/us-east-1.yaml` (EU stacks: `root/eu-west-1.yaml`, roles `fnx-ew1-terraform-backend-*`) |
| CI plan: AccessDenied on `PutObject` at `workspace new` | Read roles cannot create a workspace; the instance's first deploy does |
| `Error acquiring the state lock` | Another run holds it; `list-locks`, then `force-unlock` if abandoned |
| `!terraform.state` returns nothing | The referenced instance is not deployed in that stack yet; deploy in layer order |
| A string input rejects a `!terraform.state` value as an object | The output is a JSON string (a `*_policy`); end the read with `\| tojson` |
| ACM validation times out after 45 minutes | The stack's domain is not delegated; see [Deploying a stack](#deploying-a-stack) |
