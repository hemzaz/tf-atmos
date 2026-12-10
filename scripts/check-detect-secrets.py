#!/usr/bin/env python3
"""Fail on any new, unaudited secret in a tracked file (lint's detect-secrets step).

Same gate as the detect-secrets pre-commit hook, and single-sourced from it: the
version is `rev:` and the exclude is `exclude:` of the Yelp/detect-secrets repo in
.pre-commit-config.yaml. The hook runs against a throwaway copy of .secrets.baseline,
so a moved line (the hook rewrites the baseline and exits 3) passes; only a finding
that is not in the baseline fails (exit 1). The hook prints locations, never values.
The tool is pip-installed into a cached venv: the Atmos toolchain does not carry it.

Usage: check-detect-secrets.py (from anywhere inside the repository). Stdlib only.
"""

import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONFIG = ROOT / ".pre-commit-config.yaml"
BATCH = 500


def die(message):
    print(f"check-detect-secrets: {message}", file=sys.stderr)
    sys.exit(1)


def hook_config():
    text = CONFIG.read_text()
    block = re.search(r"Yelp/detect-secrets\s*\n(.*?)(?=\n  - repo:|\Z)", text, re.S)
    if not block:
        die(f"no Yelp/detect-secrets repo in {CONFIG.name}")
    rev = re.search(r"^\s*rev:\s*v?(\d+\.\d+\.\d+)\s*$", block.group(1), re.M)
    exclude = re.search(r"^\s*exclude:\s*'(.+)'\s*$", block.group(1), re.M)
    if not rev or not exclude:
        die(f"cannot read rev and exclude of the detect-secrets hook in {CONFIG.name}")
    return rev.group(1), exclude.group(1)


def hook_binary(version):
    cache = pathlib.Path(os.environ.get("XDG_CACHE_HOME") or pathlib.Path.home() / ".cache")
    venv = cache / "tf-atmos" / f"detect-secrets-{version}"
    hook = venv / "bin" / "detect-secrets-hook"
    if not hook.exists():
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
        spec = "detect-secrets" + "==" + version
        subprocess.run([str(venv / "bin" / "pip"), "install", "--quiet", spec], check=True)
    return hook


def main():
    version, exclude = hook_config()
    hook = hook_binary(version)
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], check=True, capture_output=True)
    tracked = [f for f in listed.stdout.decode().split("\0") if f]
    # The hook skips only the baseline path it is given (a temp copy here), so skip the real one.
    files = [f for f in tracked if f != ".secrets.baseline"]
    if not tracked:
        die("git ls-files returned no files; refusing to pass on nothing")
    failed = False
    with tempfile.TemporaryDirectory() as tmp:
        baseline = pathlib.Path(tmp) / ".secrets.baseline"
        shutil.copy(ROOT / ".secrets.baseline", baseline)
        for i in range(0, len(files), BATCH):
            run = subprocess.run(
                [str(hook), "--baseline", str(baseline), "--exclude-files", exclude, *files[i : i + BATCH]],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            # 0 clean, 3 only line numbers moved (baseline rewritten), 1 a new secret.
            if run.returncode not in (0, 3):
                failed = True
                print(run.stdout, end="")
                print(run.stderr, end="", file=sys.stderr)
    if failed:
        die("new unaudited secret(s) above; audit them (detect-secrets audit .secrets.baseline) or remove them")
    print(f"check-detect-secrets: no new secrets (detect-secrets {version}, {len(files)} tracked files)")


if __name__ == "__main__":
    main()
