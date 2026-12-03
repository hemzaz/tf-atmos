#!/usr/bin/env python3
"""Fail a vendored component (QE1) that does not match its vendor.yaml pin or was edited in place.

Offline: each source pins an exact cloudposse-terraform-components tag via ?ref={{ .Version }}
into one components/terraform/<name> (or a statement catalog into stacks/catalog/<name>/catalog);
a Cloud Posse mixins source (mixins.git//src/mixins, named <component>-mixins) adds the files it
names to its component's target and no other, as does a component's own mixin (aws-<x>.git//mixins,
named <component>-<word>-mixin, the same repository and tag as the component's source), and no two
sources of a target write one file;
vendor.lock.yaml holds a receipt per source and no other;
each receipt file (a regular file at a relative path inside the target) is on disk with its
sha256; nothing else is in the target (no extra file, symlink or empty directory) but
.terraform.lock.hcl, *_override.tf, house terraform tests (tests/*.tftest.hcl, top-level tests/
only: TESTS) and a top-level .tflint.hcl that is the repository's
.tflint.hcl verbatim plus only rule blocks disabling a rule, each after a # reason (TFLINT), and
each listed for its target in TFLINT_ALLOWLIST, which fails an entry nothing disables (stale),
and the house files HOUSE_FILE_ALLOWLIST lists by (target, file, reason), which fails an entry
whose file is missing (stale), that the pull now ships (rename it) or not named *_house.tf; no house
.tf holds a moved/removed/import block, nor an allowlisted house file a provider block; each
BYPASSED_READS override must keep `bypass = true` in its remote-state module, and no other
*_override.tf may set that module's bypass to anything else (no live remote-state read).
Atmos 1.229–1.233.2's receipt omits the version (`atmos vendor
verify` passes a changed pin), so --repull pulls the manifest into a scratch dir and fails a file
that differs from the receipt or a target the pull or the receipt lacks.
Usage: check-vendor.py [--list | --repull]   (--list prints the vendored dirs). No vendor.yaml:
exit 0. Exit 1 on a finding, 2 on a usage or tool error or (--list) a bad vendor.yaml.
YAML is read with yq (mikefarah v4).
"""

import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

MANIFEST, LOCK = "vendor.yaml", "vendor.lock.yaml"
VERSION = re.compile(r"^v?\d+\.\d+\.\d+$")
SOURCE = re.compile(r"^github\.com/cloudposse-terraform-components/aws-[a-z0-9-]+\.git"
                    r"(//[A-Za-z0-9_./-]+)?\?ref=\{\{ ?\.Version ?\}\}$")
# Cloud Posse's providers/verification mixins (the account-map-less providers.tf and friends),
# vendored into a component's own target beside its src: the component excludes the file the
# mixin replaces (excluded_paths), and the mixin source names its files in included_paths.
MIXIN_SOURCE = re.compile(r"^github\.com/cloudposse-terraform-components/mixins\.git//src/mixins"
                          r"\?ref=\{\{ ?\.Version ?\}\}$")
MIXIN_SUFFIX = "-mixins"
# A component repository's own mixins/ directory (aws-dns-delegated//mixins/providers-dns-primary.tf,
# Cloud Posse's account-map-less aws.primary), vendored the same way into that component's target.
COMPONENT_MIXIN_SOURCE = re.compile(r"^(github\.com/cloudposse-terraform-components/aws-[a-z0-9-]+\.git)//mixins"
                                    r"\?ref=\{\{ ?\.Version ?\}\}$")
# A component's src into components/terraform/<name>, or a Cloud Posse statement catalog that a
# stack !includes (aws-scp's catalog/) into stacks/catalog/<name>/catalog: atmos.yaml stacks
# included_paths is orgs/** only, so its files are never read as stack manifests.
TARGET = re.compile(r"^(components/terraform/[a-z0-9][a-z0-9-]*|stacks/catalog/[a-z0-9][a-z0-9-]*/catalog)$")
HOUSE_FILES = (".terraform.lock.hcl", "*_override.tf")
# House terraform tests of a vendored component's *_override.tf files (CI's terraform-test job
# runs components/terraform/<c>/tests): *.tftest.hcl directly in the target's top-level tests/
# directory, nothing else there and nowhere deeper.
TESTS = ("tests", "*.tftest.hcl")
# A vendored component's own tflint config: `atmos terraform lint` (the lint workflow's instance
# pass) prefers a component-local .tflint.hcl to the repository's, and Cloud Posse code cannot be
# edited to fix or annotate a finding. It may only switch house rules off (the directory pass
# already skips vendored code): the repository's config verbatim, then disabled rule blocks.
TFLINT = ".tflint.hcl"
TFLINT_TAIL = re.compile(r'(?:\n*(?:#[^\n]*\n)+rule "[a-z0-9_]+" \{\n  enabled = false\n\}\n)*\n*\Z')
TFLINT_RULE = re.compile(r'^rule "([a-z0-9_]+)" \{$', re.MULTILINE)
# The rules a vendored target's .tflint.hcl may disable, one (target, rule, reason) each, reviewed
# like code (as scripts/check-checkov-allowlist.py): an unlisted disabled rule fails, and so does
# an entry its target's .tflint.hcl does not disable (stale: drop it).
TFLINT_ALLOWLIST = (
    ("components/terraform/aws-config", "terraform_deprecated_lookup",
     "Cloud Posse aws-config v3.1.1 remote-state.tf (module global_collector_region, bypassed by "
     "remote-state_override.tf) calls lookup() with 2 arguments"),
)
# House files that are not overrides, one (target, file, reason) each, reviewed like code: what a
# *_override.tf cannot do because Terraform rejects a new block there (a data source a bypassed
# remote-state read needs). Named *_house.tf, a suffix Cloud Posse does not use, so a pull never
# ships it; the vendor pull only writes the files its included_paths match and deletes nothing. An
# unlisted house file fails (above), and so does an entry whose file is gone (stale) or that the
# pull now records (upstream took the name: rename the house file).
HOUSE_SUFFIX = "_house.tf"
# Blocks no house .tf may hold (an override or an allowlisted house file): they move, forget or
# import the vendored resources' state behind the pinned code's back.
HOUSE_BANNED_BLOCKS = ("moved", "removed", "import")
HOUSE_FILE_ALLOWLIST = (
    ("components/terraform/aws-config", "aggregator-regions_house.tf",
     "E5c3b (owner 2026-11-13): the account aggregator over named regions (CP's config module hardcodes "
     "all_regions and has no regions input) and a recorder's authorization to another region than its "
     "collector region (a shared account's EU recorder reports to the EU aggregator, recording no IAM); "
     "aggregator-regions_override.tf turns the module's aggregation off where either applies"),
    ("components/terraform/aws-guardduty", "detector_house.tf",
     "E5c OQ-W: the delegated administrator's detector, looked up in its own account and region "
     "for org-settings; remote-state_override.tf bypasses CP's live remote-state read with it"),
    ("components/terraform/aws-security-hub", "account-suppressions_house.tf",
     "E5c: automation rules filtered by account (CP's disabled_control_finding_reasons matches every "
     "account), so fnx-ew1-security suppresses the shared accounts' home-region-only controls and "
     "keeps prod-eu's findings"),
    ("components/terraform/aws-guardduty", "management-member_house.tf",
     "E5c6 (owner 2026-11-14): management_account_member_enabled and the management account's own "
     "detector in the root step (GuardDuty cannot enable it through CreateMembers); members_override.tf "
     "adds the management account to org-settings' members, which CP leaves out"),
    ("components/terraform/aws-security-hub", "management-member_house.tf",
     "E5c6 (owner 2026-11-14): management_account_member_enabled; members_override.tf adds the "
     "management account (its hub enabled by CP's root step) to org-settings' members, which CP leaves out"),
    ("components/terraform/aws-guardduty", "member-features_house.tf",
     "E5c6 (#525 review): each managed feature ENABLED on each member (aws_guardduty_member_detector_feature) "
     "after CreateMembers and the organization configuration; CP's main.tf orders the configuration after "
     "the members, so the members of step 3's first apply can keep the features off"),
    ("components/terraform/access-analyzer", "unused-access-exclusions_house.tf",
     "E5c7 (owner 2026-11-14): unused_access_exclusion_account_names (CP's analyzer has no analysis rule); "
     "unused-access_override.tf excludes those accounts from the global unused-access analyzer, so the US one "
     "leaves out prod-eu and the EU one analyses only the all-GDPR accounts (and the security account, the owner)"),
    ("components/terraform/access-analyzer", "account-analyzer_house.tf",
     "E5c7b (owner 2026-11-18): accessanalyzer_account_enabled and an ACCOUNT external-access analyzer (CP has "
     "only the two ORGANIZATION types); each non-GDPR account's US stacks get one, as the organization "
     "external-access analyzer runs only in the EU security stacks"),
)
# Cloud Posse remote-state reads the house bypasses (owner OQ-E/OQ-W: no live remote state), one
# (target, override file, module, reason) each: the override must keep `bypass = true` in that
# module's block, or Terraform reads the other stack's state at plan time again (E5c Risk 7).
BYPASSED_READS = (
    ("components/terraform/aws-guardduty", "remote-state_override.tf", "guardduty_delegated_detector",
     "step 1's detector comes from detector_house.tf, not the delegated administrator's state"),
)
# Never committed: Terraform's working dir and the files Atmos writes before a run.
IGNORED = {".terraform", "backend.tf.json", "providers_override.tf.json"}
# The scratch pull's atmos.yaml (JSON is YAML); vendor.yaml and vendor.lock.yaml are the defaults.
PULL_CONFIG = {"base_path": ".", "components": {"terraform": {"base_path": "components/terraform"}},
               "stacks": {"base_path": "stacks", "included_paths": ["**/*.yaml"], "name_pattern": "{stage}"}}
PULL_TIMEOUT = 600  # seconds for the whole re-pull


class ToolError(Exception):
    """A missing tool, a timeout or an unreadable input: exit 2."""


def load_yaml(path):
    try:
        out = subprocess.run(["yq", "-o=json", ".", path], capture_output=True, text=True, check=False, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ToolError(f"cannot run yq: {exc}") from exc
    if out.returncode != 0:
        raise ToolError(f"yq cannot read {path}: {out.stderr.strip()}")
    return json.loads(out.stdout or "null") or {}


def sources(manifest):
    return (manifest.get("spec") or {}).get("sources") or []


def receipts(lock):
    """{(source name, target): receipt}."""
    return {(a.get("name"), a.get("target")): a for a in ((lock or {}).get("artifacts") or {}).values()}


def is_mixin(src):
    return bool(MIXIN_SOURCE.match(str(src.get("source", ""))))


def target_files(have, target, errs):
    """{path: sha256} over every receipt for target; a path two receipts both record is an error."""
    found = {}
    for (_, tgt), receipt in sorted(have.items(), key=lambda kv: str(kv[0])):
        if tgt != target:
            continue
        for rel, digest in files(receipt, target, errs).items():
            if rel in found:
                errs.append(f"{target}/{rel}: written by two vendor sources (one must exclude it)")
            found[rel] = digest
    return found


def files(receipt, target, errs):
    """The receipt's {path: sha256}; an unsafe path or a non-file entry is appended to errs instead."""
    found = {}
    for entry in (receipt or {}).get("files") or []:
        path, kind = str(entry.get("path", "")), entry.get("type", "file")
        if not path or os.path.isabs(path) or ".." in path.split("/") or os.path.normpath(path) != path:
            errs.append(f"{target}: {LOCK} records unsafe path {path!r} (want a plain relative path)")
        elif kind != "file":
            errs.append(f"{target}/{path}: {LOCK} records a {kind!r}; vendored dirs hold regular files only")
        else:
            found[path] = entry.get("sha256")
    return found


def check_manifest(manifest):
    errs = []
    if manifest.get("apiVersion") != "atmos/v1" or manifest.get("kind") != "AtmosVendorConfig":
        errs.append(f"{MANIFEST}: want apiVersion atmos/v1, kind AtmosVendorConfig")
    if (manifest.get("spec") or {}).get("imports"):
        errs.append(f"{MANIFEST}: no spec.imports; declare every source in {MANIFEST}")
    names, targets, mixins = set(), {}, []
    for i, src in enumerate(sources(manifest)):
        name = src.get("component") or f"sources[{i}]"
        if name in names:
            errs.append(f"{name}: declared twice")
        names.add(name)
        if not VERSION.match(str(src.get("version", ""))):
            errs.append(f"{name}: version {src.get('version')!r} is not an exact release tag vX.Y.Z")
        tgt = src.get("targets") or []
        if is_mixin(src) or COMPONENT_MIXIN_SOURCE.match(str(src.get("source", ""))):
            mixins.append((name, src, tgt))
            continue
        if not SOURCE.match(str(src.get("source", ""))):
            errs.append(f"{name}: source is not github.com/cloudposse-terraform-components/aws-<x>.git[//dir]"
                        "?ref={{ .Version }} or mixins.git//src/mixins?ref={{ .Version }}")
        if len(tgt) != 1 or not TARGET.match(str(tgt[0])) or tgt[0] in targets:
            errs.append(f"{name}: want one target components/terraform/<name> or stacks/catalog/<name>/catalog"
                        f" no other source uses, got {tgt}")
        targets.update({t: name for t in tgt})
    by_name = {s.get("component"): s for s in sources(manifest)}
    for name, src, tgt in mixins:
        owner = targets.get(tgt[0]) if len(tgt) == 1 else None
        own = COMPONENT_MIXIN_SOURCE.match(str(src.get("source", "")))
        if own:
            parent = by_name.get(owner) or {}
            same = (str(parent.get("source", "")).startswith(own.group(1) + "//")
                    and parent.get("version") == src.get("version"))
            if (owner is None or not str(tgt[0]).startswith("components/terraform/") or not same
                    or not re.fullmatch(re.escape(owner) + r"-[a-z0-9]+-mixin", name)):
                errs.append(f"{name}: a component's own mixins source targets one components/terraform/<c> whose"
                            f" source is the same repository and version, and is named <c>-<word>-mixin, got {tgt}")
        elif owner is None or not str(tgt[0]).startswith("components/terraform/") or name != owner + MIXIN_SUFFIX:
            errs.append(f"{name}: a mixins source targets one components/terraform/<c> another source vendors"
                        f" and is named <c>{MIXIN_SUFFIX}, got {tgt}")
        paths = src.get("included_paths") or []
        if not paths or any(not re.fullmatch(r"[A-Za-z0-9_.-]+\.tf", str(p)) for p in paths):
            errs.append(f"{name}: a mixins source names its files in included_paths (<file>.tf, no glob), got {paths}")
    return errs


def on_disk(root, target):
    """(regular files, symlinks, directories) under root/target, relative to it; symlinks are not followed."""
    base, regular, links, dirs = os.path.join(root, target), [], [], []
    for dirpath, dirnames, filenames in os.walk(base):
        rel = os.path.relpath(dirpath, base)
        names = [n for n in dirnames + filenames if n not in IGNORED]
        dirnames[:] = [d for d in dirnames if d not in IGNORED and not os.path.islink(os.path.join(dirpath, d))]
        for n in names:
            path = os.path.normpath(os.path.join(rel, n))
            full = os.path.join(dirpath, n)
            (links if os.path.islink(full) else dirs if os.path.isdir(full) else regular).append(path)
    return sorted(regular), sorted(links), sorted(dirs)


def is_house_test(rel):
    """A house terraform test: <target>/tests/<name>.tftest.hcl (TESTS), not deeper."""
    head, name = os.path.split(rel)
    return head == TESTS[0] and fnmatch.fnmatch(name, TESTS[1])


def check_lock(manifest, lock, root, tflint_allowlist=None, house_allowlist=None, bypassed=None):
    errs, have, disabled, housed = [], receipts(lock), set(), set()
    bypassed = BYPASSED_READS if bypassed is None else bypassed
    tflint_allowlist = TFLINT_ALLOWLIST if tflint_allowlist is None else tflint_allowlist
    house_allowlist = HOUSE_FILE_ALLOWLIST if house_allowlist is None else house_allowlist
    errs += [f"{target}/{TFLINT}: allowlist entry {rule} has no reason" for target, rule, why in tflint_allowlist
             if not str(why or "").strip()]
    errs += [f"{target}/{name}: HOUSE_FILE_ALLOWLIST entry has no reason" for target, name, why in house_allowlist
             if not str(why or "").strip()]
    errs += [f"{target}/{name}: HOUSE_FILE_ALLOWLIST entry must be named *{HOUSE_SUFFIX} (a suffix Cloud Posse "
             "does not use)" for target, name, _ in house_allowlist if not str(name).endswith(HOUSE_SUFFIX)]
    declared = {(s.get("component"), (s.get("targets") or [None])[0]) for s in sources(manifest)}
    for name, target in sorted(set(have) - declared, key=str):
        errs.append(f"{LOCK}: receipt for {name} -> {target}, which {MANIFEST} does not declare (atmos vendor clean)")
    for name, _ in sorted(declared - set(have), key=str):
        errs.append(f"{name}: no receipt in {LOCK} (atmos vendor pull -c {name})")
    for target in sorted({t for _, t in declared & set(have)}):
        locked = target_files(have, target, errs)
        for rel, digest in sorted(locked.items()):
            path = os.path.join(root, target, rel)
            if os.path.islink(path) or not os.path.isfile(path):
                errs.append(f"{target}/{rel}: in {LOCK} but missing on disk or not a regular file")
            else:
                with open(path, "rb") as fh:
                    if hashlib.sha256(fh.read()).hexdigest() != digest:
                        errs.append(f"{target}/{rel}: edited in place (sha256 differs from {LOCK}); use a *_override.tf")
        regular, links, dirs = on_disk(root, target)
        listed = {name for tgt, name, _ in house_allowlist if tgt == target}
        for name in sorted(listed & set(locked)):
            errs.append(f"{target}/{name}: HOUSE_FILE_ALLOWLIST lists it, but {LOCK} records it "
                        "(the pull ships that name now): rename the house file")
        housed |= {(target, name) for name in listed if name in regular or name in locked}
        kept = [r for r in regular if r in locked or r == TFLINT or is_house_test(r) or r in listed
                or any(fnmatch.fnmatch(os.path.basename(r), p) for p in HOUSE_FILES)]
        errs += [f"{target}/{r}: not from the vendor pull; only {', '.join(HOUSE_FILES)}, "
                 f"{'/'.join(TESTS)}, a top-level {TFLINT} and the HOUSE_FILE_ALLOWLIST files may be added"
                 for r in regular if r not in kept]
        errs += house_block_errors(root, target, [r for r in kept if r not in locked and r.endswith(".tf")], listed)
        if TFLINT in regular and TFLINT not in locked:
            found, rules = tflint_errors(root, target, tflint_allowlist)
            errs += found
            disabled |= {(target, rule) for rule in rules}
        errs += [f"{target}/{r}: a symlink; {LOCK} records regular files only" for r in links]
        errs += [f"{target}/{d}: a directory with no vendored or house file" for d in dirs
                 if not any(k.startswith(d + "/") for k in kept)]
    errs += [f"{target}/{TFLINT}: allowlist entry {rule} ({why}) disables nothing there (stale; drop it)"
             for target, rule, why in tflint_allowlist if (target, rule) not in disabled]
    errs += [f"{target}/{name}: HOUSE_FILE_ALLOWLIST entry ({why}) names no file there (stale; drop it)"
             for target, name, why in house_allowlist if (target, name) not in housed]
    errs += bypass_errors(root, bypassed)
    return errs


def house_block_errors(root, target, house_tf, listed):
    """House .tf files (overrides and HOUSE_FILE_ALLOWLIST files) that hold a block a house file must
    not: moved/removed/import rewrite or adopt the vendored resources' state, and a provider in an
    allowlisted house file would reconfigure the component's own (an override may replace one)."""
    errs = []
    for rel in house_tf:
        with open(os.path.join(root, target, rel)) as fh:
            text = fh.read()
        banned = HOUSE_BANNED_BLOCKS + (("provider",) if rel in listed else ())
        for kind in sorted(set(re.findall(r"^(" + "|".join(banned) + r")\b", text, re.MULTILINE))):
            errs.append(f"{target}/{rel}: a {kind} block; house files may not hold {', '.join(banned)} blocks")
    return errs


def bypass_errors(root, bypassed):
    """BYPASSED_READS whose override no longer sets `bypass = true` in the module's block, or that
    another *_override.tf (merged after it, Terraform's override order) sets to anything else."""
    errs = []
    for target, name, module, why in bypassed:
        try:
            with open(os.path.join(root, target, name)) as fh:
                text = fh.read()
        except OSError:
            errs.append(f"{target}/{name}: missing; it must bypass module {module} ({why})")
            continue
        # The block runs from its header to the first closing brace at column 0 (terraform fmt); the
        # header itself may be spaced loosely (an unformatted file still overrides).
        header = r'^[ \t]*module[ \t]+"' + re.escape(module) + r'"[ \t]*\{[ \t]*\n(.*?)^\}'
        block = re.search(header, text, re.MULTILINE | re.DOTALL)
        if not block or not re.search(r"^\s*bypass\s*=\s*true\s*$", block.group(1), re.MULTILINE):
            errs.append(f"{target}/{name}: module {module} must set `bypass = true` "
                        f"(a live remote-state read otherwise; {why})")
        for other in sorted(set(fnmatch.filter(os.listdir(os.path.join(root, target)), HOUSE_FILES[1])) - {name}):
            with open(os.path.join(root, target, other)) as fh:
                blocks = re.findall(header, fh.read(), re.MULTILINE | re.DOTALL)
            values = [v.strip() for b in blocks for v in re.findall(r"^[ \t]*bypass[ \t]*=(.*)$", b, re.MULTILINE)]
            if any(v != "true" for v in values):
                errs.append(f"{target}/{other}: module {module} sets bypass to other than true "
                            f"(overrides merge, so it undoes {name}'s bypass; {why})")
    return errs


def tflint_errors(root, target, allowlist):
    """(findings, rules disabled) for a vendored target's house .tflint.hcl: the repository's
    verbatim, then disabled rule blocks, each listed for this target in the allowlist."""
    try:
        with open(os.path.join(root, TFLINT)) as fh:
            house = fh.read()
        with open(os.path.join(root, target, TFLINT)) as fh:
            local = fh.read()
    except OSError as exc:
        return [f"{target}/{TFLINT}: cannot compare with the repository's {TFLINT}: {exc}"], set()
    if not (local.startswith(house) and TFLINT_TAIL.fullmatch(local[len(house):])):
        return [f"{target}/{TFLINT}: must be the repository's {TFLINT} verbatim, then only "
                '`rule "<name>" {\n  enabled = false\n}` blocks, each after a # reason line'], set()
    rules = set(TFLINT_RULE.findall(local[len(house):]))
    listed = {rule for tgt, rule, _ in allowlist if tgt == target}
    return [f"{target}/{TFLINT}: disables {rule}, which TFLINT_ALLOWLIST does not list for {target}"
            for rule in sorted(rules - listed)], rules


def repull(lock):
    """Findings where a fresh pull of the manifest differs from the committed receipt."""
    with tempfile.TemporaryDirectory(prefix="check-vendor-") as scratch:
        # realpath: on macOS $TMPDIR is under the /var symlink, and Atmos rejects a target it
        # resolves outside the base path ("invalid vendor lock target").
        tmp = os.path.realpath(scratch)
        shutil.copy(MANIFEST, os.path.join(tmp, MANIFEST))
        with open(os.path.join(tmp, "atmos.yaml"), "w") as fh:
            json.dump(PULL_CONFIG, fh)
        os.makedirs(os.path.join(tmp, "stacks"))
        cmd = ["atmos", "vendor", "pull", "--everything", "--refresh-lock", "--base-path", tmp,
               "--config", os.path.join(tmp, "atmos.yaml")]
        try:
            # cwd=tmp: Atmos 1.229 resolves the lock target against the working directory.
            out = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True, check=False, timeout=PULL_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ToolError(f"--repull cannot run atmos: {exc}") from exc
        if out.returncode != 0:
            raise ToolError(f"atmos vendor pull failed:\n{out.stdout}{out.stderr}")
        fresh, have = receipts(load_yaml(os.path.join(tmp, LOCK))), receipts(lock)
    errs = []
    for key in sorted(set(fresh) | set(have), key=str):
        name, target = key
        if key not in fresh or key not in have:
            errs.append(f"{name} -> {target}: in {'the committed ' + LOCK if key in have else 'a fresh pull'} only")
            continue
        pulled, locked = files(fresh[key], target, errs), files(have[key], target, errs)
        errs += [f"{target}/{rel}: differs from a fresh pull of its pinned version"
                 for rel in sorted(set(pulled) | set(locked)) if pulled.get(rel) != locked.get(rel)]
    return errs


def main(argv):
    flags = set(argv[1:])
    if len(argv) > 2 or not flags <= {"--list", "--repull"}:
        print("usage: check-vendor.py [--list | --repull]", file=sys.stderr)
        return 2
    if not os.path.exists(MANIFEST):
        if "--list" not in flags:
            print(f"check-vendor: no {MANIFEST}, nothing is vendored")
        return 0
    try:
        manifest = load_yaml(MANIFEST)
        errs = check_manifest(manifest)
        if "--list" in flags:
            if errs:
                raise ToolError(f"{MANIFEST} is invalid, so no vendored dirs are listed: " + "; ".join(errs))
            print("".join(f"{t}\n" for t in dict.fromkeys(s["targets"][0] for s in sources(manifest))), end="")
            return 0
        lock = load_yaml(LOCK) if os.path.exists(LOCK) else {}
        errs = errs or check_lock(manifest, lock, ".")
        # Atmos refuses to pull a manifest with no sources, so there is nothing to re-pull.
        if not errs and "--repull" in flags and sources(manifest):
            errs = repull(lock)
    except ToolError as exc:
        print(f"check-vendor: {exc}", file=sys.stderr)
        return 2
    for err in errs:
        print(f"check-vendor: {err}")
    if not errs:
        print(f"check-vendor: {len(sources(manifest))} vendor source(s) match {MANIFEST} and {LOCK}")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
