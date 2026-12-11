#!/usr/bin/env python3
"""
Software Kitchen — Portable Layer 2 Deterministic Guard
Reads `.kitchen/kitchen.toml` and executes 6 deterministic safety gates:
  Gate 1: Self-defense & protected infrastructure check
  Gate 2: Credential & secret scanner on staged additions
  Gate 3: Anti-cheating suppression ban & protected-test weakening guard
  Gate 4: Configurable architectural boundary invariants
  Gate 5: Linter & typechecker
  Gate 6: Unit test suite & fast deterministic smoke check
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any, Dict, List, Tuple

CORE_DIR = Path(__file__).resolve().parent
SUPPORTED_SCHEMA_VERSION = 1
CONFIG_PATH = Path(os.getenv("KITCHEN_CONFIG", ".kitchen/kitchen.toml"))

DEFAULT_SECRET_PATTERNS = [
    r"AIza[0-9A-Za-z\-_]{35}",
    r"sk-proj-[a-zA-Z0-9_\-]{32,}",
    r"sk-ant-api[a-zA-Z0-9_\-]{32,}",
    r"gh[pous]_[0-9a-zA-Z]{36}",
    r"xox[baprs]-[0-9a-zA-Z]{10,48}",
    r"-----BEGIN (RSA|EC|DSA|OPENSSH) PRIVATE",
]

DEFAULT_BANNED_SUPPRESSIONS = [
    r"biome-ignore",
    r"eslint-disable",
    r"@ts-ignore",
    r"@ts-nocheck",
    r"#\s*noqa",
    r"#\s*type:\s*ignore",
    r"pragma:\s*no cover",
    r"\.skip\(",
    r"test\.skip",
    r"it\.skip",
    r"describe\.skip",
    r"@pytest\.mark\.skip",
]


def get_core_version() -> str:
    version_file = CORE_DIR / "VERSION"
    return version_file.read_text(encoding="utf-8").strip() if version_file.exists() else "dev"


def run_cmd(cmd: List[str], stream: bool = False) -> Tuple[int, str, str]:
    if stream:
        proc = subprocess.run(cmd)
        return proc.returncode, "", ""
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return proc.returncode, proc.stdout, proc.stderr


def load_config(config_path: Path = CONFIG_PATH) -> Dict[str, Any]:
    if not config_path.exists():
        print(f"[FAIL] Missing Kitchen config at {config_path}", file=sys.stderr)
        sys.exit(1)
    with config_path.open("rb") as f:
        cfg = tomllib.load(f)
    schema_version = cfg.get("project", {}).get("schema_version", 1)
    if schema_version != SUPPORTED_SCHEMA_VERSION:
        print(
            f"[FAIL] Unsupported kitchen.toml schema_version={schema_version} "
            f"(this core supports schema_version={SUPPORTED_SCHEMA_VERSION}).",
            file=sys.stderr,
        )
        sys.exit(1)
    return cfg


def get_staged_files(include_deleted: bool = False) -> List[str]:
    cmd = ["git", "diff", "--cached", "--name-only"]
    if not include_deleted:
        cmd.append("--diff-filter=d")
    _, out, _ = run_cmd(cmd)
    return [line.strip() for line in out.splitlines() if line.strip()]


def get_staged_diff(paths: List[str] | None = None, exclude: List[str] | None = None) -> str:
    cmd = ["git", "diff", "--cached", "-U0"]
    pathspecs: List[str] = []
    if paths:
        pathspecs.extend(paths)
    if exclude:
        pathspecs.extend(f":!{p}" for p in exclude)
    if pathspecs:
        cmd.append("--")
        cmd.extend(pathspecs)
    _, out, _ = run_cmd(cmd)
    return out


def added_lines(diff_text: str) -> List[str]:
    return [
        line[1:]
        for line in diff_text.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]


def removed_lines(diff_text: str) -> List[str]:
    return [
        line[1:]
        for line in diff_text.splitlines()
        if line.startswith("-") and not line.startswith("---")
    ]


def check_protected_files(all_staged_files: List[str], protected: List[str]) -> str | None:
    for p in protected:
        if any(p in f for f in all_staged_files):
            return p
    return None


def find_secret_violation(lines: List[str], extra_patterns: List[str] | None = None) -> str | None:
    patterns = DEFAULT_SECRET_PATTERNS + (extra_patterns or [])
    for pattern in patterns:
        regex = re.compile(pattern)
        for line in lines:
            if regex.search(line):
                return pattern
    return None


def find_suppression_violation(
    lines: List[str], extra_banned: List[str] | None = None
) -> Tuple[str, List[str]] | None:
    banned = DEFAULT_BANNED_SUPPRESSIONS + (extra_banned or [])
    for pattern in banned:
        regex = re.compile(pattern)
        hits = [line for line in lines if regex.search(line)]
        if hits:
            return pattern, hits
    return None


def check_assertion_weakening(diff_text: str, assertion_regex: str) -> Tuple[bool, int, int]:
    assert_re = re.compile(assertion_regex)
    rem = sum(1 for line in removed_lines(diff_text) if assert_re.search(line))
    add = sum(1 for line in added_lines(diff_text) if assert_re.search(line))
    return (rem > add), rem, add


def fail(msg: str) -> None:
    print(f"[FAIL] {msg}", file=sys.stderr)
    sys.exit(1)


def run_shell_template(cmd_template: str, cmd_prefix: str = "", staged_files: List[str] | None = None) -> None:
    if not cmd_template.strip():
        return
    expanded = cmd_template
    if "{staged_files}" in expanded:
        if not staged_files:
            return
        quoted = " ".join(shlex.quote(p) for p in staged_files)
        expanded = expanded.replace("{staged_files}", quoted)
    full_cmd = f"{cmd_prefix}{expanded}".strip()
    print(f"--> Running: {full_cmd}")
    code, _, _ = run_cmd(["bash", "-lc", full_cmd], stream=True)
    if code != 0:
        fail(f"Command failed (exit {code}): {full_cmd}")


def main() -> None:
    cfg = load_config()
    project = cfg.get("project", {})
    guard = cfg.get("guard", {})
    cmd_prefix = project.get("cmd_prefix", "")

    print("================================================================")
    print(f"==> [Layer 2: Guard] {project.get('name', 'Software Kitchen')} (core v{get_core_version()})")
    print("================================================================")

    staged_files = get_staged_files(include_deleted=False)
    all_staged_files = get_staged_files(include_deleted=True)
    if not all_staged_files:
        print("[PASS] No staged changes to verify.")
        sys.exit(0)

    # Gate 1: Self-defense
    if os.getenv("KITCHEN_ALLOW_INFRA_EDIT", "0") != "1":
        hit = check_protected_files(all_staged_files, guard.get("protected_files", []))
        if hit:
            fail(
                f"Gate Tampering Detected! Attempted to modify protected infrastructure: '{hit}'\n"
                "       (Humans: set KITCHEN_ALLOW_INFRA_EDIT=1 to override intentionally.)"
            )

    # Gate 2: Secret scanner
    full_added = added_lines(get_staged_diff())
    secret_hit = find_secret_violation(full_added, guard.get("extra_secret_patterns", []))
    if secret_hit:
        fail(f"Secret Scanner Violation! Matched pattern: '{secret_hit}'")

    # Gate 3a: Anti-cheating suppressions
    exclude = guard.get("suppression_exclude_paths", [".kitchen/", "AGENTS.md", "plan.md"])
    code_added = added_lines(get_staged_diff(exclude=exclude))
    suppression_hit = find_suppression_violation(code_added, guard.get("extra_banned_suppressions", []))
    if suppression_hit:
        pattern, hits = suppression_hit
        preview = "\n".join(f"  + {h}" for h in hits[:5])
        fail(f"Anti-Cheating Violation: '{pattern}' added in staged diff!\n{preview}")

    # Gate 3b: Protected test immutability
    assertion_regex = guard.get("assertion_regex", r"(assert\b|expect\()")
    for test_file in guard.get("protected_tests", []):
        if test_file in staged_files:
            tdiff = get_staged_diff(paths=[test_file])
            weakened, rem, add = check_assertion_weakening(tdiff, assertion_regex)
            if weakened:
                fail(
                    f"Test Weakening Detected in '{test_file}'! "
                    f"Removed {rem} assertions vs {add} added."
                )

    # Gate 4: Configurable architectural boundary invariants
    for rule in guard.get("boundaries", []):
        path_re = re.compile(rule["path_regex"])
        forbid_re = re.compile(rule["forbid_regex"])
        matched_files = [f for f in staged_files if path_re.search(f)]
        for mf in matched_files:
            fdiff = get_staged_diff(paths=[mf])
            for line in added_lines(fdiff):
                if forbid_re.search(line):
                    fail(
                        f"Architectural Invariant Broken [{rule.get('name', 'boundary')}] in '{mf}':\n"
                        f"       {rule.get('message', 'Forbidden pattern detected.')}"
                    )

    # Gate 5: Linter & typechecker
    lint_exts = tuple(guard.get("lint_extensions", []))
    lint_targets = [f for f in staged_files if not lint_exts or f.endswith(lint_exts)]
    run_shell_template(guard.get("lint_cmd", ""), cmd_prefix, staged_files=lint_targets)
    run_shell_template(guard.get("typecheck_cmd", ""), cmd_prefix)

    # Gate 6: Unit test suite & fast deterministic smoke check
    run_shell_template(guard.get("unit_test_cmd", ""), cmd_prefix)
    run_shell_template(guard.get("smoke_cmd", ""), cmd_prefix)

    print("[PASS] All Layer 2 gates cleared.")
    sys.exit(0)


if __name__ == "__main__":
    main()
