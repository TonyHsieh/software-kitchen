#!/usr/bin/env python3
"""
Software Kitchen — Non-Destructive Project Initializer
Run from a consumer repository root after adding `.kitchen/core` via `git subtree`:
    python3 .kitchen/core/init.py

What it does:
  1. Copies starter templates (`kitchen.toml`, `REVIEW.md`, `STATE.md`) into `.kitchen/`
     ONLY if they do not already exist.
  2. Creates `.kitchen/evals/reports/`.
  3. Sets repo-local `git config core.hooksPath .kitchen/core/hooks`.
  4. Ensures transient report paths are present in `.gitignore`.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

CORE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = CORE_DIR / "templates"
GITIGNORE_ENTRIES = [
    ".kitchen/evals/reports/",
    ".kitchen/eval_report.json",
]


def init_repo(repo_root: Path) -> None:
    kitchen_dir = repo_root / ".kitchen"
    kitchen_dir.mkdir(parents=True, exist_ok=True)
    (kitchen_dir / "evals" / "reports").mkdir(parents=True, exist_ok=True)

    for name in ("kitchen.toml", "REVIEW.md", "STATE.md"):
        src = TEMPLATES_DIR / name
        dst = kitchen_dir / name
        if dst.exists():
            print(f"[skip] {dst.relative_to(repo_root)} already exists")
        elif src.exists():
            shutil.copy2(src, dst)
            print(f"[init] Created {dst.relative_to(repo_root)}")

    gitignore = repo_root / ".gitignore"
    existing = gitignore.read_text(encoding="utf-8").splitlines() if gitignore.exists() else []
    missing = [entry for entry in GITIGNORE_ENTRIES if entry not in existing]
    if missing:
        prefix = "\n" if existing and existing[-1].strip() else ""
        with gitignore.open("a", encoding="utf-8") as f:
            f.write(prefix + "\n".join(missing) + "\n")
        print(f"[init] Added {', '.join(missing)} to .gitignore")

    if (repo_root / ".git").exists():
        proc = subprocess.run(
            ["git", "config", "core.hooksPath", ".kitchen/core/hooks"],
            cwd=repo_root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if proc.returncode == 0:
            print("[init] Configured git core.hooksPath = .kitchen/core/hooks")
        else:
            print(f"[warn] Could not set git core.hooksPath: {proc.stderr.strip()}", file=sys.stderr)

    print("\n[DONE] Software Kitchen initialized. Next steps:")
    print("  1. Customize .kitchen/kitchen.toml and AGENTS.md")
    print("  2. Verify: python3 .kitchen/core/orchestrator.py --check-only --skip-live-qa --skip-score")


def main() -> None:
    init_repo(Path.cwd())


if __name__ == "__main__":
    main()
