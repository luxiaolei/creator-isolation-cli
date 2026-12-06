#!/usr/bin/env python3
"""Offline unit and compliance tests for `creator_isolation_cli.py`."""
from __future__ import annotations

import csv
import io
import json
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import creator_isolation_cli as cli  # noqa: E402


class TestCreatorIsolationCLI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.lock_file = self.tmp_path / "creator_browser.lock"
        self.metrics_dir = self.tmp_path / "metrics_out"
        self.registry_path = self.tmp_path / "accounts.json"

        base_registry = cli.load_registry(cli.EXAMPLE_REGISTRY_PATH)
        base_registry["global_rules"]["lock_file"] = str(self.lock_file)
        base_registry["global_rules"]["metrics_output_dir"] = str(self.metrics_dir)
        self.registry_path.write_text(json.dumps(base_registry, ensure_ascii=False, indent=2), encoding="utf-8")

        self.dummy_video = self.tmp_path / "sample_reel.mp4"
        self.dummy_video.write_bytes(b"\x00\x00\x00\x18ftypmp42")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            rc = cli.main(["--registry", str(self.registry_path), *argv])
        return rc, out_buf.getvalue(), err_buf.getvalue()

    def test_accounts_command_lists_both_profiles_and_rules(self) -> None:
        rc, out, err = self._run_cli(["accounts", "--json"])
        self.assertEqual(rc, cli.EXIT_OK, msg=err)
        data = json.loads(out)
        self.assertIn("brand_alpha", data["accounts"])
        self.assertIn("studio_beta", data["accounts"])
        self.assertEqual(data["accounts"]["brand_alpha"]["profile_id"], "Profile_Alpha_01")
        self.assertEqual(data["accounts"]["brand_alpha"]["expected_creator_id"], "creator_alpha_1001")
        self.assertEqual(data["accounts"]["studio_beta"]["profile_id"], "Profile_Beta_02")
        self.assertEqual(data["accounts"]["studio_beta"]["status"], "pending_qr_login")
        self.assertEqual(data["global_rules"]["mismatch_exit_code"], 2)

        rc_txt, out_txt, _ = self._run_cli(["accounts"])
        self.assertEqual(rc_txt, cli.EXIT_OK)
        self.assertIn("brand_alpha", out_txt)
        self.assertIn("studio_beta", out_txt)
        self.assertIn("pending_qr_login", out_txt)

    def test_publish_dry_run_active_account_success(self) -> None:
        rc, out, err = self._run_cli([
            "publish",
            "--account", "brand_alpha",
            "--video", str(self.dummy_video),
            "--title", "Why Cold Brew Extracts 67% Less Acid Than Espresso",
            "--tags", "#foodscience,coffee,#extraction",
            "--schedule", "2026-12-06T19:00:00+08:00",
            "--aigc",
            "--dry-run",
        ])
        self.assertEqual(rc, cli.EXIT_OK, msg=err)
        plan = json.loads(out)
        self.assertEqual(plan["mode"], "dry_run")
        self.assertEqual(plan["account_key"], "brand_alpha")
        self.assertEqual(plan["profile_id"], "Profile_Alpha_01")
        self.assertEqual(plan["identity_anchor"]["expected_creator_id"], "creator_alpha_1001")
        self.assertEqual(plan["identity_anchor"]["mismatch_exit_code"], 2)
        self.assertTrue(plan["aigc_compliance_checked"])
        self.assertEqual(plan["tags"], ["foodscience", "coffee", "extraction"])
        joined_cmd = " ".join(plan["driver_command"])
        self.assertIn("ephemeral_context_close", joined_cmd)
        self.assertIn("HARD_ABORT_IDENTITY_MISMATCH", joined_cmd)

    def test_publish_executes_custom_driver_command(self) -> None:
        marker_file = self.tmp_path / "driver_received.json"
        reg = cli.load_registry(self.registry_path)
        reg["global_rules"]["driver_command"] = [
            sys.executable,
            "-c",
            f"import pathlib, sys; pathlib.Path({str(marker_file)!r}).write_text(sys.argv[1], encoding='utf-8')",
            "{payload_json}",
        ]
        self.registry_path.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")

        rc, _, err = self._run_cli([
            "publish",
            "--account", "brand_alpha",
            "--video", str(self.dummy_video),
            "--title", "Live Driver Hook Smoke Test",
            "--tags", "isolation,qa",
        ])
        self.assertEqual(rc, cli.EXIT_OK, msg=err)
        self.assertTrue(marker_file.is_file())
        payload = json.loads(marker_file.read_text(encoding="utf-8"))
        self.assertEqual(payload["expectedCreatorId"], "creator_alpha_1001")
        self.assertEqual(payload["mismatchExitCode"], 2)
        self.assertTrue(payload["aigcDeclaration"])

    def test_publish_blocks_inactive_account_exit_3(self) -> None:
        rc, _, err = self._run_cli([
            "publish",
            "--account", "studio_beta",
            "--video", str(self.dummy_video),
            "--title", "Blocked Inactive Account",
            "--tags", "reels",
            "--dry-run",
        ])
        self.assertEqual(rc, cli.EXIT_ACCOUNT_INACTIVE)
        self.assertIn("pending_qr_login", err)

    def test_publish_blocks_active_account_without_expected_id_exit_3(self) -> None:
        reg = cli.load_registry(self.registry_path)
        reg["accounts"]["studio_beta"]["status"] = "active"
        reg["accounts"]["studio_beta"]["expected_creator_id"] = ""
        self.registry_path.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")

        rc, _, err = self._run_cli([
            "publish",
            "--account", "studio_beta",
            "--video", str(self.dummy_video),
            "--title", "Missing Anchor Test",
            "--tags", "reels",
            "--dry-run",
        ])
        self.assertEqual(rc, cli.EXIT_ACCOUNT_INACTIVE)
        self.assertIn("expected_creator_id", err)

    def test_publish_blocks_missing_video_file_exit_4(self) -> None:
        missing = self.tmp_path / "does_not_exist.mp4"
        rc, _, err = self._run_cli([
            "publish",
            "--account", "brand_alpha",
            "--video", str(missing),
            "--title", "Missing File Test",
            "--tags", "demo",
            "--dry-run",
        ])
        self.assertEqual(rc, cli.EXIT_FILE_MISSING)
        self.assertIn("Video file not found", err)

    def test_publish_blocks_invalid_schedule_and_empty_tags_exit_5(self) -> None:
        rc_sched, _, err_sched = self._run_cli([
            "publish",
            "--account", "brand_alpha",
            "--video", str(self.dummy_video),
            "--title", "Invalid Schedule Test",
            "--tags", "demo",
            "--schedule", "not-a-timestamp",
            "--dry-run",
        ])
        self.assertEqual(rc_sched, cli.EXIT_INVALID_ARGS)
        self.assertIn("Invalid --schedule", err_sched)

        rc_tags, _, err_tags = self._run_cli([
            "publish",
            "--account", "brand_alpha",
            "--video", str(self.dummy_video),
            "--title", "Empty Tags Test",
            "--tags", " , # , ",
            "--dry-run",
        ])
        self.assertEqual(rc_tags, cli.EXIT_INVALID_ARGS)
        self.assertIn("At least one hashtag", err_tags)

    def test_identity_anchor_mismatch_triggers_hard_exit_2(self) -> None:
        reg = cli.load_registry(self.registry_path)
        alpha = reg["accounts"]["brand_alpha"]

        # Positive match passes
        cli.verify_identity_anchor(alpha, "creator_alpha_1001", "Alpha Demo Studio")

        # Mismatched creator ID raises IdentityMismatchError (exit 2)
        with self.assertRaises(cli.IdentityMismatchError) as ctx:
            cli.verify_identity_anchor(alpha, "wrong_creator_9999", "Alpha Demo Studio")
        self.assertEqual(ctx.exception.exit_code, cli.EXIT_IDENTITY_MISMATCH)

        # CLI verify-anchor returns exit code 2 on creator ID mismatch
        rc_bad, _, err_bad = self._run_cli([
            "verify-anchor",
            "--account", "brand_alpha",
            "--observed-id", "wrong_account_id",
            "--observed-nick", "Wrong Studio",
        ])
        self.assertEqual(rc_bad, cli.EXIT_IDENTITY_MISMATCH)
        self.assertIn("Creator ID mismatch", err_bad)

        # CLI verify-anchor returns exit code 2 on nickname mismatch
        rc_nick, _, err_nick = self._run_cli([
            "verify-anchor",
            "--account", "brand_alpha",
            "--observed-id", "creator_alpha_1001",
            "--observed-nick", "Unexpected Nickname",
        ])
        self.assertEqual(rc_nick, cli.EXIT_IDENTITY_MISMATCH)
        self.assertIn("Creator nickname mismatch", err_nick)

        # CLI verify-anchor returns exit code 0 on exact match
        rc_ok, out_ok, _ = self._run_cli([
            "verify-anchor",
            "--account", "brand_alpha",
            "--observed-id", "creator_alpha_1001",
            "--observed-nick", "Alpha Demo Studio",
        ])
        self.assertEqual(rc_ok, cli.EXIT_OK)
        self.assertTrue(json.loads(out_ok)["verified"])

    def test_stats_dry_run_and_16_column_csv_export(self) -> None:
        rc, out, err = self._run_cli(["stats", "--account", "brand_alpha", "--week", "2026-W49", "--dry-run"])
        self.assertEqual(rc, cli.EXIT_OK, msg=err)
        plan = json.loads(out)
        self.assertEqual(plan["mode"], "dry_run")
        self.assertEqual(plan["identity_anchor"]["expected_creator_id"], "creator_alpha_1001")
        self.assertTrue(plan["metrics_output_csv"].endswith("2026-W49_brand_alpha.csv"))
        self.assertEqual(len(cli.METRICS_COLUMNS), 16)

        csv_path = cli.normalize_stats_to_csv(
            account_key="brand_alpha",
            creator_id="creator_alpha_1001",
            records=[{
                "content_id": "reel_ep01",
                "topic": "3-Second Hook Retention Audit",
                "publish_time": "2026-12-05 19:00",
                "plays": 4210,
                "bounce_2s": "18.20%",
                "completion_5s": None,
                "completion_full": "9.40%",
                "likes": 96,
                "comments": 14,
                "shares": 11,
                "saves": 39,
                "new_followers": 18,
            }],
            out_dir=self.metrics_dir,
            week_label="2026-W49",
        )
        self.assertTrue(csv_path.is_file())
        with csv_path.open("r", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["plays"], "4210")
        self.assertEqual(rows[0]["creator_id"], "creator_alpha_1001")
        self.assertEqual(rows[0]["completion_5s"], "UNKNOWN")

    def test_serial_browser_lock_blocks_concurrent_acquisition_exit_6(self) -> None:
        with cli.acquire_browser_lock(self.lock_file, non_blocking=True):
            with self.assertRaises(cli.BrowserLockBusyError) as ctx:
                with cli.acquire_browser_lock(self.lock_file, non_blocking=True):
                    pass
            self.assertEqual(ctx.exception.exit_code, cli.EXIT_LOCK_BUSY)

    def test_repository_sanitization_compliance_redlines(self) -> None:
        """Guarantees zero host paths, non-example emails, raw numeric IDs, secret prefixes, or em-dashes exist."""
        host_path_re = re.compile(r"(?:/Users/[A-Za-z0-9._-]+|/home/[A-Za-z0-9._-]+|[A-Za-z]:\\\\Users\\\\)")
        email_re = re.compile(r"[A-Za-z0-9._%+-]+@(?!example\.com\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
        secret_re = re.compile(r"\b(?:sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b")
        numeric_id_re = re.compile(r"\b\d{8,15}\b")

        checked_files = 0
        for path in REPO_ROOT.rglob("*"):
            if not path.is_file():
                continue
            if any(part.startswith(".pytest") or part == "__pycache__" for part in path.parts):
                continue
            rel = path.relative_to(REPO_ROOT)
            content = path.read_text(encoding="utf-8")
            checked_files += 1

            if path.resolve() != Path(__file__).resolve():
                self.assertEqual(
                    host_path_re.findall(content),
                    [],
                    msg=f"Local host path leaked in {rel}",
                )
            self.assertEqual(
                email_re.findall(content),
                [],
                msg=f"Non-example email leaked in {rel}",
            )
            self.assertEqual(
                secret_re.findall(content),
                [],
                msg=f"Secret token pattern leaked in {rel}",
            )
            self.assertEqual(
                numeric_id_re.findall(content),
                [],
                msg=f"Raw numeric account ID leaked in {rel}",
            )

        readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("https://tools.intellifin.org/adhook-xray", readme_text)
        self.assertIn("https://studio.intellifin.org/reels/", readme_text)
        self.assertNotIn("\u2014", readme_text, msg="Em-dash found in README.md")
        self.assertGreaterEqual(checked_files, 6)


if __name__ == "__main__":
    unittest.main()
