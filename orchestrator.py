#!/usr/bin/env python3
"""
Software Kitchen — Portable Orchestrator
Implements the config-driven dev -> learn -> guard -> review -> score loop:
  - Interactive mode (--check-only): Run Guard -> Review -> Live QA -> Scorecard once.
  - Autonomous mode (--maker-cmd "..."): Dispatch an external maker CLI up to 3 retries
    with structured failure feedback and a safe stash-based circuit breaker.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shlex
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

CORE_DIR = Path(__file__).resolve().parent
SUPPORTED_SCHEMA_VERSION = 1
CONFIG_PATH = Path(os.getenv("KITCHEN_CONFIG", ".kitchen/kitchen.toml"))
MAX_RETRY_BUDGET = 3
PENDING_REVIEW_PATH = Path(".kitchen/evals/pending_review.md")

REVIEW_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["APPROVED", "CHANGES_REQUESTED"]},
        "diff_line_count": {"type": "integer"},
        "confidence_score": {"type": "number"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "file": {"type": "string"},
                    "line": {"type": "integer"},
                    "category": {
                        "type": "string",
                        "enum": [
                            "TAUTOLOGICAL_TEST",
                            "MISSING_TEST_FOR_BRANCH",
                            "YAGNI_BLOAT",
                            "LEFTOVER_ARTIFACT",
                        ],
                    },
                    "issue": {"type": "string"},
                    "remediation": {"type": "string"},
                },
                "required": ["file", "line", "category", "issue", "remediation"],
            },
        },
        "summary": {"type": "string"},
    },
    "required": ["decision", "diff_line_count", "findings", "summary"],
}

BASE_REVIEWER_PROMPT = """You are an adversarial, deterministic Code Review Subagent operating in a maker-vs-checker loop.
You did NOT write this code. Your objective is NOT style nitpicking (linters already ran).
Your ONLY task is to catch test cheating, over-engineering, and leftover artifacts in small git diffs.

EVALUATION CRITERIA:
1. TEST SUBSTANCE: Reject tautological tests (assert True, expect(mock).toBe(mock)), and tests that do not exercise new branches.
2. PONYTAIL / YAGNI: Reject new boilerplate/helpers when standard built-ins exist. Reject unnecessary new dependencies.
3. RESIDUAL HYGIENE: Flag leftover print/console.log statements, TODOs, and debug flags.
4. DECISION RULE: If `findings` is non-empty, you MUST set `decision` to `"CHANGES_REQUESTED"`."""


def get_core_version() -> str:
    version_file = CORE_DIR / "VERSION"
    return version_file.read_text(encoding="utf-8").strip() if version_file.exists() else "dev"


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


def run_cmd(cmd: List[str], env: Optional[Dict[str, str]] = None) -> Tuple[int, str, str]:
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    return proc.returncode, proc.stdout, proc.stderr


def stage_safely(explicit_files: List[str]) -> None:
    """Safe staging: only stage explicitly listed files or modified tracked files (never git add -A)."""
    if explicit_files:
        run_cmd(["git", "add", "--", *explicit_files])
    else:
        run_cmd(["git", "add", "-u"])


def get_staged_diff() -> str:
    _, stdout, _ = run_cmd(["git", "diff", "--cached"])
    return stdout if stdout.strip() else ""


def execute_layer_2_guard(explicit_files: List[str], allow_infra: bool = False) -> Tuple[bool, str]:
    guard_script = CORE_DIR / "guard.py"
    if not guard_script.exists():
        return False, f"Missing portable Layer 2 guard at {guard_script}"

    stage_safely(explicit_files)
    env = os.environ.copy()
    if allow_infra:
        env["KITCHEN_ALLOW_INFRA_EDIT"] = "1"
    code, stdout, stderr = run_cmd([sys.executable, str(guard_script)], env=env)
    return (code == 0), f"{stdout}\n{stderr}".strip()


def build_reviewer_prompt(domain_rules: List[str]) -> str:
    if not domain_rules:
        return BASE_REVIEWER_PROMPT + "\n\nOutput valid JSON matching the schema only."
    extra = "\n".join(f"- {r}" for r in domain_rules)
    return f"{BASE_REVIEWER_PROMPT}\n\nPROJECT-SPECIFIC RULES:\n{extra}\n\nOutput valid JSON matching the schema only."


def query_local_reviewer(diff_text: str, review_cfg: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    if not diff_text.strip():
        return "APPROVED", {"summary": "No staged diff to review.", "diff_line_count": 0, "findings": []}

    max_lines = int(review_cfg.get("max_atomic_diff_lines", 300))
    diff_lines = len(diff_text.strip().splitlines())
    if diff_lines > max_lines:
        return "ESCALATE", {
            "reason": f"Diff size ({diff_lines} lines) exceeds local reviewer limit ({max_lines} lines).",
            "diff_line_count": diff_lines,
        }

    endpoint = (
        os.getenv("REVIEW_ENDPOINT")
        or os.getenv("OLLAMA_ENDPOINT")
        or review_cfg.get("review_endpoint")
        or review_cfg.get("ollama_endpoint")
        or "http://127.0.0.1:8080/v1/chat/completions"
    )
    model = os.getenv("LOCAL_MODEL", review_cfg.get("local_model", "qwen4-local"))
    timeout = int(os.getenv("REVIEW_TIMEOUT_SECONDS", str(review_cfg.get("timeout_seconds", 90))))
    api_key = os.getenv("REVIEW_API_KEY", review_cfg.get("api_key", ""))
    system_prompt = build_reviewer_prompt(review_cfg.get("domain_rules", []))
    user_prompt = f"Review this git diff:\n\n```diff\n{diff_text}\n```"
    is_openai_chat = endpoint.rstrip("/").endswith("/chat/completions")

    if is_openai_chat:
        payload: Dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.1,
            "stream": False,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "kitchen_review",
                    "schema": REVIEW_JSON_SCHEMA,
                    "strict": True,
                },
            },
        }
        if review_cfg.get("enable_thinking", False) is False:
            payload["chat_template_kwargs"] = {"enable_thinking": False}
    else:
        payload = {
            "model": model,
            "system": system_prompt,
            "prompt": user_prompt,
            "format": REVIEW_JSON_SCHEMA,
            "stream": False,
            "options": {"temperature": 0.1, "num_ctx": 8192},
        }

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            res_body = json.loads(response.read().decode("utf-8"))
            raw_content = (
                res_body["choices"][0]["message"]["content"]
                if is_openai_chat
                else res_body["response"]
            )
            parsed_json = json.loads(raw_content)
            decision = parsed_json.get("decision", "CHANGES_REQUESTED")
            if parsed_json.get("findings"):
                decision = "CHANGES_REQUESTED"
                parsed_json["decision"] = "CHANGES_REQUESTED"
            return decision, parsed_json
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, IndexError, TypeError) as e:
        return "ESCALATE", {
            "reason": f"Local review service unavailable or returned invalid JSON ({e}).",
            "diff_line_count": diff_lines,
        }


def write_escalation_brief(reason: str, diff_text: str) -> None:
    PENDING_REVIEW_PATH.parent.mkdir(parents=True, exist_ok=True)
    brief = (
        "# Pending Independent Review (Escalated from Layer 3)\n\n"
        f"- **Reason:** {reason}\n"
        "- **Rubric:** Audit the staged diff strictly against `.kitchen/REVIEW.md` and `AGENTS.md`.\n"
        "- **Action:** Run an independent reviewer subagent and emit strict JSON (`APPROVED` or `CHANGES_REQUESTED`).\n\n"
        "```diff\n"
        f"{diff_text[:12000]}\n"
        "```\n"
    )
    PENDING_REVIEW_PATH.write_text(brief, encoding="utf-8")


def format_reviewer_findings(review_data: Dict[str, Any]) -> str:
    lines = [
        "### REJECTION BY INDEPENDENT REVIEWER (Layer 3)",
        f"Summary: {review_data.get('summary', 'Code quality issues found.')}\n",
        "Required Remediations:",
    ]
    for finding in review_data.get("findings", []):
        lines.append(
            f"- [{finding.get('category')}] {finding.get('file')}:{finding.get('line')}\n"
            f"  Issue: {finding.get('issue')}\n"
            f"  Fix:   {finding.get('remediation')}"
        )
    return "\n".join(lines)


def run_live_qa(cfg: Dict[str, Any], skip_live_qa: bool) -> Tuple[bool, str, str]:
    live_cfg = cfg.get("live_qa", {})
    cmd_template = live_cfg.get("cmd", "").strip()
    report_path = live_cfg.get("report_path", ".kitchen/evals/reports/live_qa_report.json")

    if skip_live_qa:
        return True, "Skipped Live QA (--skip-live-qa).", ""
    if not cmd_template:
        return True, "No live_qa.cmd configured in kitchen.toml.", ""

    Path(report_path).parent.mkdir(parents=True, exist_ok=True)
    prefix = cfg.get("project", {}).get("cmd_prefix", "")
    expanded = cmd_template.replace("{report_out}", shlex.quote(report_path))
    full_cmd = f"{prefix}{expanded}".strip()
    code, stdout, stderr = run_cmd(["bash", "-lc", full_cmd])
    return (code == 0), f"{stdout}\n{stderr}".strip(), report_path


def run_layer_4_scorecard(
    review_decision: str,
    live_qa_report: str,
    skip_score: bool,
) -> Tuple[bool, str]:
    if skip_score:
        return True, "Skipped Layer 4 scorecard (--skip-score)."
    eval_script = CORE_DIR / "scorecard.py"
    if not eval_script.exists():
        return True, "No Layer 4 scorecard configured."

    cmd = [sys.executable, str(eval_script), "--review-decision", review_decision]
    if live_qa_report and Path(live_qa_report).exists():
        cmd += ["--live-qa-report", live_qa_report]
    code, stdout, stderr = run_cmd(cmd)
    return (code == 0), f"{stdout}\n{stderr}".strip()


def invoke_maker_agent(maker_cmd: str, task_prompt: str, retry_feedback: str = "") -> bool:
    print(f"\n--> [Maker Agent] Dispatching task: '{task_prompt}'")
    if retry_feedback:
        print("    [Maker Agent] Injecting structured feedback via KITCHEN_FEEDBACK env var.")
    env = os.environ.copy()
    env["KITCHEN_TASK"] = task_prompt
    env["KITCHEN_FEEDBACK"] = retry_feedback
    code, stdout, stderr = run_cmd(shlex.split(maker_cmd), env=env)
    if stdout.strip():
        print(stdout.strip())
    if stderr.strip():
        print(stderr.strip(), file=sys.stderr)
    return code == 0


def safe_circuit_breaker_rollback() -> None:
    """Save the failed patch to disk and stash tracked changes (never git reset --hard)."""
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    patch_path = Path(f".kitchen/evals/reports/failed_patch_{stamp}.diff")
    patch_path.parent.mkdir(parents=True, exist_ok=True)
    diff = get_staged_diff()
    if diff:
        patch_path.write_text(diff, encoding="utf-8")
        print(f"[*] Saved failed patch snapshot to {patch_path}")
    run_cmd(["git", "stash", "push", "--keep-index", "-m", f"kitchen-circuit-breaker-{stamp}"])
    run_cmd(["git", "reset", "HEAD"])
    print("[*] Stashed tracked changes safely (untracked files preserved).")


def run_single_check_pass(
    cfg: Dict[str, Any],
    explicit_files: List[str],
    skip_live_qa: bool,
    skip_score: bool,
    allow_infra: bool,
) -> Tuple[bool, str, str]:
    # Layer 2 Guard
    print("\n--> [Layer 2: Guard] Running deterministic pre-commit gates...")
    l2_passed, l2_log = execute_layer_2_guard(explicit_files, allow_infra=allow_infra)
    if not l2_passed:
        return False, "LAYER_2_FAILED", f"### DETERMINISTIC GATE FAILURE (Layer 2)\n{l2_log}"
    print("[+] Layer 2 deterministic gates PASSED.")

    # Layer 3 Local Reviewer (with independent subagent escalation)
    diff = get_staged_diff()
    print("--> [Layer 3: Review] Inspecting staged diff with local reviewer...")
    decision, review_data = query_local_reviewer(diff, cfg.get("review", {}))
    if decision == "CHANGES_REQUESTED":
        return False, "CHANGES_REQUESTED", format_reviewer_findings(review_data)
    if decision == "ESCALATE":
        reason = review_data.get("reason", "Escalated to independent reviewer.")
        print(f"[*] Layer 3 Escalate Triggered: {reason}")
        write_escalation_brief(reason, diff)
        print(f"[*] Wrote independent review brief -> {PENDING_REVIEW_PATH}")
    else:
        print(f"[+] Local Reviewer APPROVED: {review_data.get('summary')}")

    # Layer 3 Live / Replay QA
    print("--> [Layer 3: Live QA] Running live/replay QA check...")
    qa_passed, qa_log, qa_report = run_live_qa(cfg, skip_live_qa=skip_live_qa)
    if not qa_passed:
        return False, "LIVE_QA_FAILED", f"### LIVE / REPLAY QA FAILURE (Layer 3)\n{qa_log}"
    print(f"[+] Layer 3 Live QA: {qa_log.splitlines()[0] if qa_log else 'PASSED'}")

    # Layer 4 Scorecard
    print("--> [Layer 4: Score] Computing weighted engineering & eval scorecard...")
    score_passed, score_log = run_layer_4_scorecard(decision, qa_report, skip_score=skip_score)
    print(score_log)
    if not score_passed:
        return False, "SCORE_BELOW_THRESHOLD", f"### LAYER 4 SCORECARD FAILURE\n{score_log}"

    return True, decision, ""


def main() -> None:
    cfg = load_config()
    project_name = cfg.get("project", {}).get("name", "Software Kitchen")
    local_model = os.getenv("LOCAL_MODEL", cfg.get("review", {}).get("local_model", "qwen4-local"))

    parser = argparse.ArgumentParser(description="Software Kitchen Portable Orchestrator")
    parser.add_argument("task", nargs="?", default="Verify staged changes", help="Task description")
    parser.add_argument("--check-only", action="store_true", help="Run Guard -> Review -> Live QA -> Score once")
    parser.add_argument("--maker-cmd", type=str, default="", help="Autonomous maker CLI command")
    parser.add_argument("--files", nargs="*", default=[], help="Explicit file paths to stage safely")
    parser.add_argument("--skip-live-qa", action="store_true", help="Skip configured live_qa.cmd")
    parser.add_argument("--skip-score", action="store_true", help="Skip Layer 4 Scorecard")
    parser.add_argument("--allow-infra-edit", action="store_true", help="Human override for Gate 1")
    args = parser.parse_args()

    print("================================================================")
    print(f"      SOFTWARE KITCHEN HARNESS — {project_name} (core v{get_core_version()})")
    print(f" Task: {args.task}")
    mode = "CHECK-ONLY (Interactive)" if (args.check_only or not args.maker_cmd) else f"AUTONOMOUS ({args.maker_cmd})"
    print(f" Mode: {mode} | Local Reviewer: {local_model}")
    print("================================================================")

    if args.check_only or not args.maker_cmd:
        ok, status, feedback = run_single_check_pass(
            cfg,
            explicit_files=args.files,
            skip_live_qa=args.skip_live_qa,
            skip_score=args.skip_score,
            allow_infra=args.allow_infra_edit,
        )
        if not ok:
            print(f"\n[FAIL] Kitchen check stopped at {status}:\n{feedback}")
            sys.exit(1)
        print(f"\n[SUCCESS] All Kitchen gates cleared (Review={status}).")
        sys.exit(0)

    feedback_payload = ""
    for attempt in range(1, MAX_RETRY_BUDGET + 1):
        print(f"\n--- Attempt {attempt}/{MAX_RETRY_BUDGET} ---")
        invoke_maker_agent(args.maker_cmd, args.task, retry_feedback=feedback_payload)
        ok, status, feedback = run_single_check_pass(
            cfg,
            explicit_files=args.files,
            skip_live_qa=args.skip_live_qa,
            skip_score=args.skip_score,
            allow_infra=args.allow_infra_edit,
        )
        if ok:
            print(f"\n[SUCCESS] All Kitchen gates cleared on attempt {attempt} (Review={status}).")
            sys.exit(0)
        print(f"\n[-] Attempt {attempt}/{MAX_RETRY_BUDGET} rejected ({status}).")
        feedback_payload = feedback

    print("\n" + "=" * 64)
    print(f"[FATAL] CIRCUIT BREAKER TRIPPED: Exceeded {MAX_RETRY_BUDGET} retries.")
    safe_circuit_breaker_rollback()
    print("[!] Task escalated to human engineer with diagnostic traces.")
    print("=" * 64)
    sys.exit(1)


if __name__ == "__main__":
    main()
