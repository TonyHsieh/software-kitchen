import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import guard
import init as kitchen_init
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


if __name__ == "__main__":
    unittest.main()
