import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import guard
import init as kitchen_init
import orchestrator
import scorecard


class TestGuardGates(unittest.TestCase):
    def test_protected_files_blocks_core_directory(self) -> None:
        hit = guard.check_protected_files(
            ["src/app.py", ".kitchen/core/guard.py"],
            [".kitchen/core/", "AGENTS.md"],
        )
        self.assertEqual(hit, ".kitchen/core/")

    def test_protected_files_allows_normal_source(self) -> None:
        hit = guard.check_protected_files(
            ["src/app.py", "tests/test_app.py"],
            [".kitchen/core/", "AGENTS.md"],
        )
        self.assertIsNone(hit)

    def test_secret_scanner_detects_default_and_extra_patterns(self) -> None:
        # Synthetic token matching Twilio Account SID pattern
        fake_sid = "AC" + "a1b2c3d4" * 4
        self.assertIsNotNone(
            guard.find_secret_violation([f'TWILIO_SID = "{fake_sid}"'], [r"AC[0-9a-fA-F]{32}"])
        )
        self.assertIsNone(guard.find_secret_violation(['TWILIO_SID = os.getenv("TWILIO_SID")']))

    def test_suppression_scanner_blocks_cheats(self) -> None:
        res = guard.find_suppression_violation(["x = 1  # type: ignore"])
        self.assertIsNotNone(res)
        self.assertIsNone(guard.find_suppression_violation(["x = 1  # normal comment"]))

    def test_assertion_weakening_detection(self) -> None:
        weakened_diff = "\n".join([
            "-    assert booking.ok",
            "-    assert booking.id is not None",
            "+    assert booking.ok",
        ])
        weakened, rem, add = guard.check_assertion_weakening(weakened_diff, r"(assert\b|expect\()")
        self.assertTrue(weakened)
        self.assertEqual((rem, add), (2, 1))

        safe_diff = "\n".join([
            "-    assert booking.ok",
            "+    assert booking.ok",
            "+    assert booking.confirmed",
        ])
        weakened, rem, add = guard.check_assertion_weakening(safe_diff, r"(assert\b|expect\()")
        self.assertFalse(weakened)
        self.assertEqual((rem, add), (1, 2))

    def test_schema_version_check_rejects_unknown_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "kitchen.toml"
            cfg_path.write_text('[project]\nschema_version = 99\nname = "Bad"\n', encoding="utf-8")
            with self.assertRaises(SystemExit) as ctx:
                guard.load_config(cfg_path)
            self.assertEqual(ctx.exception.code, 1)


class TestScorecard(unittest.TestCase):
    def test_autonomy_tier_boundaries(self) -> None:
        self.assertEqual(scorecard.determine_autonomy_tier(96.0, True), "TRANSACT")
        self.assertEqual(scorecard.determine_autonomy_tier(90.0, True), "CONTAIN")
        self.assertEqual(scorecard.determine_autonomy_tier(75.0, True), "ASSIST")
        self.assertEqual(scorecard.determine_autonomy_tier(69.9, True), "SHADOW / OFF")
        self.assertEqual(scorecard.determine_autonomy_tier(99.0, False), "SHADOW / OFF")


class TestInitRepo(unittest.TestCase):
    def test_init_is_non_destructive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            kitchen_init.init_repo(root)
            manifest = root / ".kitchen" / "kitchen.toml"
            self.assertTrue(manifest.exists())
            self.assertTrue((root / ".kitchen" / "REVIEW.md").exists())
            self.assertTrue((root / ".kitchen" / "STATE.md").exists())
            self.assertTrue((root / ".kitchen" / "evals" / "reports").is_dir())
            gitignore = (root / ".gitignore").read_text(encoding="utf-8")
            self.assertIn(".kitchen/evals/reports/", gitignore)
            self.assertIn(".kitchen/eval_report.json", gitignore)

            # Customizing kitchen.toml must not be overwritten on re-run
            manifest.write_text('# custom\n', encoding="utf-8")
            kitchen_init.init_repo(root)
            self.assertEqual(manifest.read_text(encoding="utf-8"), "# custom\n")


class TestLocalReviewer(unittest.TestCase):
    def _start_stub_server(self, response_body: Dict[str, Any]) -> tuple[HTTPServer, List[Dict[str, Any]]]:
        captured: List[Dict[str, Any]] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8")
                captured.append({
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "body": json.loads(raw),
                })
                encoded = json.dumps(response_body).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, format: str, *args: Any) -> None:
                return

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, captured

    def test_openai_chat_completions_endpoint_llama_cpp(self) -> None:
        review_json = {
            "decision": "APPROVED",
            "diff_line_count": 2,
            "findings": [],
            "summary": "Clean atomic diff.",
        }
        server, captured = self._start_stub_server({
            "choices": [{"message": {"content": json.dumps(review_json)}}],
        })
        try:
            port = server.server_address[1]
            decision, data = orchestrator.query_local_reviewer(
                "+x = 1\n+assert x == 1\n",
                {
                    "review_endpoint": f"http://127.0.0.1:{port}/v1/chat/completions",
                    "local_model": "qwen4-local",
                    "api_key": "local-llama-cpp",
                    "enable_thinking": False,
                    "timeout_seconds": 10,
                },
            )
            self.assertEqual(decision, "APPROVED")
            self.assertEqual(data["summary"], "Clean atomic diff.")
            self.assertEqual(len(captured), 1)
            req = captured[0]
            self.assertEqual(req["path"], "/v1/chat/completions")
            self.assertEqual(req["auth"], "Bearer local-llama-cpp")
            self.assertEqual(req["body"]["model"], "qwen4-local")
            self.assertEqual(req["body"]["response_format"]["type"], "json_schema")
            self.assertEqual(req["body"]["chat_template_kwargs"], {"enable_thinking": False})
        finally:
            server.shutdown()
            server.server_close()

    def test_legacy_ollama_generate_endpoint_backward_compatible(self) -> None:
        review_json = {
            "decision": "CHANGES_REQUESTED",
            "diff_line_count": 1,
            "findings": [{
                "file": "app.py",
                "line": 10,
                "category": "LEFTOVER_ARTIFACT",
                "issue": "Debug print left in code.",
                "remediation": "Remove print statement.",
            }],
            "summary": "Remove leftover debug print.",
        }
        server, captured = self._start_stub_server({"response": json.dumps(review_json)})
        try:
            port = server.server_address[1]
            decision, data = orchestrator.query_local_reviewer(
                "+print('debug')\n",
                {
                    "ollama_endpoint": f"http://127.0.0.1:{port}/api/generate",
                    "local_model": "qwen2.5-coder:7b",
                },
            )
            self.assertEqual(decision, "CHANGES_REQUESTED")
            self.assertEqual(len(data["findings"]), 1)
            self.assertEqual(captured[0]["path"], "/api/generate")
            self.assertIn("prompt", captured[0]["body"])
            self.assertIn("format", captured[0]["body"])
        finally:
            server.shutdown()
            server.server_close()

    def test_non_empty_findings_force_changes_requested(self) -> None:
        review_json = {
            "decision": "APPROVED",
            "diff_line_count": 2,
            "findings": [{
                "file": "app.py",
                "line": 2,
                "category": "LEFTOVER_ARTIFACT",
                "issue": "Leftover debug print.",
                "remediation": "Remove print.",
            }],
            "summary": "Leftover debug print.",
        }
        server, _ = self._start_stub_server({
            "choices": [{"message": {"content": json.dumps(review_json)}}],
        })
        try:
            port = server.server_address[1]
            decision, data = orchestrator.query_local_reviewer(
                "+print('DEBUG')\n",
                {"review_endpoint": f"http://127.0.0.1:{port}/v1/chat/completions"},
            )
            self.assertEqual(decision, "CHANGES_REQUESTED")
            self.assertEqual(data["decision"], "CHANGES_REQUESTED")
        finally:
            server.shutdown()
            server.server_close()

    def test_malformed_openai_response_escalates(self) -> None:
        server, _ = self._start_stub_server({"choices": [{"message": {"content": "not-json"}}]})
        try:
            port = server.server_address[1]
            decision, data = orchestrator.query_local_reviewer(
                "+x = 1\n",
                {"review_endpoint": f"http://127.0.0.1:{port}/v1/chat/completions"},
            )
            self.assertEqual(decision, "ESCALATE")
            self.assertIn("invalid JSON", data["reason"])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
