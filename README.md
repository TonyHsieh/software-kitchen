# Software Kitchen — Portable Agentic Harness

A lightweight, zero-dependency (Python 3.11+ stdlib) **`dev → learn → guard → review → score → merge`** harness for shipping code with AI agents without letting quality, architecture, or safety drift.

Designed to be vendored cleanly into any repository at `.kitchen/core/` via **`git subtree`**, keeping upstream engine upgrades completely separate from repo-owned config (`kitchen.toml`, `evals/`, `STATE.md`, `REVIEW.md`).

---

## Why the Software Kitchen Exists

AI coding agents are fast, but left unchecked they tend to fail in predictable ways:
- **Test cheating:** Adding `# noqa` / `biome-ignore` / `.skip()`, deleting failing assertions, or mocking out the exact business logic under test.
- **Architectural rot:** Violating module boundaries (e.g., voice handlers writing directly to a calendar API, or renderers mutating game state).
- **Silent regressions:** Passing unit tests while breaking end-to-end latency, edge cases, or safety invariants.
- **Session amnesia:** Losing sprint state, known bugs, and guardrails between chat sessions.

The Software Kitchen fixes this with **4 layered gates**:
1. **Layer 1 — Learn (`AGENTS.md` + `.kitchen/STATE.md`):** Persistent architectural "Fences" and a sprint/handoff ledger.
2. **Layer 2 — Guard (`.kitchen/core/guard.py` + `hooks/pre-commit`):** Deterministic pre-commit back pressure (infrastructure self-defense, secret scanning, anti-cheat bans, protected-test immutability, architectural boundary regexes, lint/typecheck, unit & smoke tests).
3. **Layer 3 — Independent Review & Live QA (`.kitchen/core/orchestrator.py` + `.kitchen/REVIEW.md`):** Local Ollama (`qwen2.5-coder:7b`) audit for small diffs (`<= 150` lines), automatically escalating larger diffs or offline Ollama to a fresh decoupled reviewer subagent (`pending_review.md`), followed by optional `[live_qa]`.
4. **Layer 4 — Quantitative Scorecard (`.kitchen/core/scorecard.py`):** Weighted 0–100 score mapped to an **Autonomy Tier** (`SHADOW / OFF` → `ASSIST` → `CONTAIN` → `TRANSACT`) and logged to `.kitchen/evals/score_history.jsonl`.

---

## Requirements

- **Python 3.11+** (standard library only — zero third-party packages; no virtualenv, `devenv`, `direnv`, or `pip install` needed).
- **Git** with `git subtree` (included in standard Git installations).

---

## Quick Install (`git subtree`)

From your target repository root (requires at least one commit on your repo):

```bash
# 1. Add software-kitchen as a named remote (one-time per repo)
git remote add kitchen git@github.com:TonyHsieh/software-kitchen.git

# 2. Vendor software-kitchen into .kitchen/core/
git subtree add --prefix=.kitchen/core kitchen v0.1.0 --squash

# 3. Initialize repo-owned templates (.kitchen/kitchen.toml, REVIEW.md, STATE.md), hooksPath, and .gitignore
python3 .kitchen/core/init.py

# 4. Verify the harness runs cleanly
python3 .kitchen/core/orchestrator.py --check-only --skip-live-qa --skip-score
```

> **Next Step:** Customize `.kitchen/kitchen.toml` and `AGENTS.md`. For a full setup walkthrough (including a Voice Answering & Calendaring preset), read **`.kitchen/core/path.md`**.

---

## Upgrading & Contributing Back (`git subtree`)

Because `.kitchen/core/` is tracked as a subtree and completely separate from `.kitchen/kitchen.toml` and `.kitchen/evals/`:

- **Pull upstream harness improvements into a project repo:**
  ```bash
  git subtree pull --prefix=.kitchen/core kitchen main --squash
  ```
  *(Or pin a release tag like `v0.1.0` instead of `main`.)*

- **Push a harness fix made in a project repo back to `software-kitchen`:**
  ```bash
  git subtree push --prefix=.kitchen/core kitchen feat/my-fix
  ```

---

## Consumer Repository Layout

```text
.kitchen/
├── core/                  # UPSTREAM-OWNED (git subtree from software-kitchen)
│   ├── VERSION
│   ├── guard.py           # Layer 2 deterministic gate engine
│   ├── orchestrator.py    # Full Guard -> Review -> Live QA -> Scorecard runner
│   ├── scorecard.py       # Layer 4 weighted 0-100 scorecard & Autonomy Tier gate
│   ├── init.py            # Non-destructive project initializer
│   ├── hooks/pre-commit   # Path-agnostic pre-commit shim -> ../guard.py
│   ├── templates/         # Starter kitchen.toml, REVIEW.md, STATE.md
│   └── tests/             # Core harness unit tests (python3 -m unittest)
├── kitchen.toml           # REPO-OWNED manifest (never overwritten by subtree pull)
├── REVIEW.md              # REPO-OWNED independent review rubric
├── STATE.md               # REPO-OWNED sprint checklist & handoff ledger
└── evals/                 # REPO-OWNED gold sets, QA scripts, score_history.jsonl
```

---

## Daily Interactive Loop

1. Read `AGENTS.md` and `.kitchen/STATE.md`; cut a feature branch (`git checkout -b feat/<short-name>`).
2. Implement the minimal change + branch-covering tests; format touched files.
3. Run:
   ```bash
   python3 .kitchen/core/orchestrator.py --check-only --files <modified-files>
   ```
4. If Layer 3 returns `ESCALATE`, hand `.kitchen/evals/pending_review.md` + `.kitchen/REVIEW.md` + `AGENTS.md` to a fresh, independent reviewer subagent until it returns **`APPROVED`**.
5. Commit explicit files (`git add -- <files>`), merge `--no-ff` into `main`, and update `.kitchen/STATE.md`.

### Hard Anti-Patterns (Never Do)
- Never run `git add -A` or `git reset --hard HEAD`.
- Never pass `KITCHEN_ALLOW_INFRA_EDIT=1` as an agent (human override only).
- Never add `# noqa`, `# type: ignore`, `biome-ignore`, `@ts-ignore`, or `.skip()` to bypass gates.
- Never weaken `protected_tests` or mock out core business invariants under test.

---

## Running Core Self-Tests

Inside the `software-kitchen` repo (or from any consumer repo):
```bash
python3 -m unittest discover -s tests -v
```
