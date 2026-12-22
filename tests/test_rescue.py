import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from patcher import arc_patch
from sync import arc_sync, rescue
from sync.sidebar_parser import APPLE_EPOCH_OFFSET

REPO_ROOT = Path(__file__).resolve().parent.parent
CLI_PATH = REPO_ROOT / "bin" / "arc-forever"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
SAMPLE_SIDEBAR = FIXTURES_DIR / "sample_sidebar.json"


class TestInitOfflineAuth(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("patcher.process_guard.find_running_arc_pids", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_init_when_missing_verifies_exact_arc_schema_and_apple_nsdate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            supp = root / "Arc"
            bk = root / "backups"

            before_apple = time.time() - APPLE_EPOCH_OFFSET
            res = rescue.init_offline_auth(
                support_dir=supp,
                backup_root=bk,
                name="Rescue User",
                email="rescue@arc.local",
            )
            after_apple = time.time() - APPLE_EPOCH_OFFSET

            self.assertEqual(res["action"], "initialized")
            self.assertEqual(res["previous_status"], "missing")
            self.assertIsNone(res["backup_path"])

            auth_file = supp / "StorableAuthState.json"
            self.assertTrue(auth_file.exists())
            data = json.loads(auth_file.read_text(encoding="utf-8"))

            # Exact top-level and nested keys matching verified real Arc schema
            self.assertEqual(set(data.keys()), {"version", "session"})
            self.assertIs(type(data["version"]), int)
            self.assertEqual(data["version"], 1)

            session = data["session"]
            self.assertEqual(set(session.keys()), {"user", "finishedOnboarding", "wasExistingUser"})
            self.assertIs(session["finishedOnboarding"], True)
            self.assertIs(session["wasExistingUser"], True)

            user = session["user"]
            self.assertEqual(set(user.keys()), {"name", "avatarUrl", "id", "email", "createdAt"})
            self.assertEqual(user["name"], "Rescue User")
            self.assertEqual(user["email"], "rescue@arc.local")
            self.assertEqual(user["avatarUrl"], "")
            self.assertIsInstance(user["id"], str)
            self.assertTrue(len(user["id"]) >= 16)

            # createdAt MUST be Apple NSDate reference date (epoch 2001-01-01), NOT Unix epoch (~1.7e9)
            created_at = user["createdAt"]
            self.assertIsInstance(created_at, float)
            self.assertGreaterEqual(created_at, before_apple - 1.0)
            self.assertLessEqual(created_at, after_apple + 1.0)
            self.assertLess(created_at, 1_200_000_000.0)

    def test_init_replaces_signed_out_and_empty_with_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            supp = root / "Arc"
            bk = root / "backups"
            supp.mkdir()

            # Case 1: signed-out (session: null)
            auth_file = supp / "StorableAuthState.json"
            signed_out_raw = json.dumps({"version": 1, "session": None}, indent=2)
            auth_file.write_text(signed_out_raw, encoding="utf-8")

            res = rescue.init_offline_auth(support_dir=supp, backup_root=bk)
            self.assertEqual(res["previous_status"], "signed_out")
            self.assertIsNotNone(res["backup_path"])
            self.assertEqual(Path(res["backup_path"]).read_text(encoding="utf-8"), signed_out_raw)
            self.assertTrue(rescue.inspect_auth_state(auth_file)["has_valid_session"])

            # Case 2: empty file
            auth_file.write_text("", encoding="utf-8")
            res2 = rescue.init_offline_auth(support_dir=supp, backup_root=bk)
            self.assertEqual(res2["previous_status"], "empty")
            self.assertIsNotNone(res2["backup_path"])
            self.assertTrue(rescue.inspect_auth_state(auth_file)["has_valid_session"])

    def test_refuses_overwrite_valid_session_unless_force_and_always_backs_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            supp = root / "Arc"
            bk = root / "backups"
            supp.mkdir()
            auth_file = supp / "StorableAuthState.json"
            existing = rescue.build_offline_auth_payload(name="Original", email="orig@example.invalid", user_id="orig-id-1234567890")
            orig_text = json.dumps(existing, indent=2) + "\n"
            auth_file.write_text(orig_text, encoding="utf-8")

            # Without --force: must refuse and leave file intact
            with self.assertRaises(rescue.RescueError):
                rescue.init_offline_auth(support_dir=supp, backup_root=bk, force=False)
            self.assertEqual(auth_file.read_text(encoding="utf-8"), orig_text)
            self.assertFalse(bk.exists())

            # With --force: creates backup first, then replaces
            res = rescue.init_offline_auth(
                support_dir=supp,
                backup_root=bk,
                name="Replaced",
                email="new@arc.local",
                force=True,
            )
            self.assertEqual(res["previous_status"], "valid")
            self.assertIsNotNone(res["backup_path"])
            self.assertEqual(Path(res["backup_path"]).read_text(encoding="utf-8"), orig_text)
            updated = json.loads(auth_file.read_text(encoding="utf-8"))
            self.assertEqual(updated["session"]["user"]["name"], "Replaced")
            self.assertEqual(updated["session"]["user"]["email"], "new@arc.local")

    def test_dry_run_makes_no_disk_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            supp = root / "Arc"
            bk = root / "backups"
            res = rescue.init_offline_auth(support_dir=supp, backup_root=bk, lock=True, dry_run=True)
            self.assertEqual(res["action"], "dry_run")
            self.assertTrue(res["would_lock"])
            self.assertFalse((supp / "StorableAuthState.json").exists())
            self.assertFalse(bk.exists())

    def test_lock_option_creates_guard_backup_and_sets_uchg(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            supp = root / "Arc"
            bk = root / "backups"
            auth_file = supp / "StorableAuthState.json"
            try:
                res = rescue.init_offline_auth(support_dir=supp, backup_root=bk, lock=True)
                self.assertTrue(res["locked"])
                guard = bk / "StorableAuthState.guard.json"
                self.assertTrue(guard.exists())
                self.assertEqual(guard.read_bytes(), auth_file.read_bytes())
                if shutil.which("chflags"):
                    self.assertTrue(rescue._is_immutable_file(auth_file))
            finally:
                if auth_file.exists() and shutil.which("chflags"):
                    subprocess.run(["chflags", "nouchg", str(auth_file)], check=False)


class TestRecoverSidebar(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("patcher.process_guard.find_running_arc_pids", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write_minimal_sidebar(self, path: Path, space_title: str, tab_count: int) -> None:
        raw = json.loads(SAMPLE_SIDEBAR.read_text(encoding="utf-8"))
        # Adjust title for distinction if needed; optionally trim spaces
        raw["sidebar"]["containers"][1]["spaces"][1]["title"] = space_title
        if tab_count == 0:
            raw["sidebar"]["containers"][1]["spaces"] = []
            raw["sidebar"]["containers"][1]["topAppsContainerIDs"] = []
            raw["sidebar"]["containers"][1]["items"] = []
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(raw), encoding="utf-8")

    def test_discover_ranking_skips_corrupted_and_empty_and_restores_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            supp = root / "Arc"
            bk = root / "backups"
            supp.mkdir()
            bk.mkdir()

            # Active sidebar is wiped/empty
            active = supp / "StorableSidebar.json"
            active.write_text('{"version": 1, "sidebar": {"containers": []}}\n', encoding="utf-8")

            # Older intact Arc snapshot
            snap_old = supp / "StorableSidebar.2026-12-01-10-00-00-000.json"
            self._write_minimal_sidebar(snap_old, "OldSpace", tab_count=6)
            os.utime(snap_old, (1_700_000_100, 1_700_000_100))

            # Newer intact backup snapshot
            snap_bk = bk / "cold-backup-20261220-120000" / "StorableSidebar.json"
            self._write_minimal_sidebar(snap_bk, "NewestIntact", tab_count=6)
            os.utime(snap_bk, (1_700_000_200, 1_700_000_200))

            # Even newer but EMPTY snapshot (should rank BELOW intact snapshots!)
            snap_empty = supp / "StorableSidebar.2026-12-22-01-00-00-000.json"
            self._write_minimal_sidebar(snap_empty, "Empty", tab_count=0)
            os.utime(snap_empty, (1_700_000_300, 1_700_000_300))

            # Even newer CORRUPTED JSON snapshot (should rank LAST!)
            snap_corrupt = supp / "StorableSidebar.2026-12-22-02-00-00-000.json"
            snap_corrupt.write_text("{truncated-json", encoding="utf-8")
            os.utime(snap_corrupt, (1_700_000_400, 1_700_000_400))

            current, cands = rescue.discover_sidebar_snapshots(support_dir=supp, backup_root=bk)
            self.assertIsNotNone(current)
            self.assertTrue(current.is_empty)
            self.assertEqual(len(cands), 4)

            # Rank 1: Newest intact backup; Rank 2: Older intact Arc snapshot; Rank 3: Empty; Rank 4: Corrupt
            self.assertEqual(cands[0].path.resolve(), snap_bk.resolve())
            self.assertEqual(cands[0].rank, 1)
            self.assertTrue(cands[0].is_intact)
            self.assertEqual(cands[0].spaces, 2)
            self.assertEqual(cands[0].pinned_tabs, 6)
            self.assertEqual(cands[0].folders, 2)

            self.assertEqual(cands[1].path.resolve(), snap_old.resolve())
            self.assertTrue(cands[1].is_intact)

            self.assertEqual(cands[2].path.resolve(), snap_empty.resolve())
            self.assertTrue(cands[2].valid_json)
            self.assertTrue(cands[2].is_empty)
            self.assertFalse(cands[2].is_intact)

            self.assertEqual(cands[3].path.resolve(), snap_corrupt.resolve())
            self.assertFalse(cands[3].valid_json)
            self.assertFalse(cands[3].is_intact)

            # Formatted table contains key columns and values
            table = rescue.format_sidebar_recovery_table(current, cands, supp, bk)
            self.assertIn("Spaces", table)
            self.assertIn("Pinned", table)
            self.assertIn("Folders", table)
            self.assertIn("no (corrupt)", table)
            self.assertIn("yes (empty)", table)

            # Refuse restoring corrupted or empty snapshot without --force
            with self.assertRaises(rescue.RescueError):
                rescue.restore_sidebar_snapshot(str(snap_corrupt), support_dir=supp, backup_root=bk)
            with self.assertRaises(rescue.RescueError):
                rescue.restore_sidebar_snapshot(str(snap_empty), support_dir=supp, backup_root=bk)

            # Restore 'latest' -> skips corrupt & empty, picks snap_bk, backs up active first
            orig_active_bytes = active.read_bytes()
            res = rescue.restore_sidebar_snapshot("latest", support_dir=supp, backup_root=bk)
            self.assertEqual(res["action"], "restored")
            self.assertEqual(Path(res["source"]).resolve(), snap_bk.resolve())
            self.assertIsNotNone(res["backup_path"])
            self.assertEqual(Path(res["backup_path"]).read_bytes(), orig_active_bytes)
            self.assertEqual(active.read_bytes(), snap_bk.read_bytes())

            # Explicit restore of snap_old also creates a new pre-restore backup
            res_old = rescue.restore_sidebar_snapshot(snap_old.name, support_dir=supp, backup_root=bk)
            self.assertEqual(Path(res_old["source"]).resolve(), snap_old.resolve())
            self.assertEqual(active.read_bytes(), snap_old.read_bytes())
            self.assertEqual(Path(res_old["backup_path"]).read_bytes(), snap_bk.read_bytes())

            # --force allows overriding refusal on empty snapshot
            res_forced = rescue.restore_sidebar_snapshot(
                str(snap_empty), support_dir=supp, backup_root=bk, force=True
            )
            self.assertTrue(res_forced["forced"])
            self.assertEqual(active.read_bytes(), snap_empty.read_bytes())

    def test_refuses_restoring_active_onto_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            supp = root / "Arc"
            bk = root / "backups"
            active = supp / "StorableSidebar.json"
            self._write_minimal_sidebar(active, "Active", tab_count=6)
            with self.assertRaises(rescue.RescueError):
                rescue.restore_sidebar_snapshot(str(active), support_dir=supp, backup_root=bk)


class TestCLIIntegration(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("patcher.process_guard.find_running_arc_pids", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_cli_help_and_end_to_end_rescue_subcommands(self):
        help_res = subprocess.run(
            [sys.executable, str(CLI_PATH), "--help"],
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertIn("init-offline-auth", help_res.stdout)
        self.assertIn("recover-sidebar", help_res.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            supp = root / "Arc"
            bk = root / "backups"
            supp.mkdir()

            # 1. init-offline-auth via unified CLI (--allow-running keeps subprocess deterministic even if host Arc is open)
            r_init = subprocess.run(
                [
                    sys.executable,
                    str(CLI_PATH),
                    "init-offline-auth",
                    "--support-dir",
                    str(supp),
                    "--backup-dir",
                    str(bk),
                    "--name",
                    "CLI Tester",
                    "--email",
                    "cli@arc.local",
                    "--allow-running",
                    "--json",
                ],
                text=True,
                capture_output=True,
                check=True,
            )
            out_init = json.loads(r_init.stdout)
            self.assertEqual(out_init["action"], "initialized")
            self.assertEqual(out_init["payload"]["session"]["user"]["name"], "CLI Tester")

            # 2. Running again without --force fails with exit code 2
            r_refuse = subprocess.run(
                [
                    sys.executable,
                    str(CLI_PATH),
                    "init-offline-auth",
                    "--support-dir",
                    str(supp),
                    "--backup-dir",
                    str(bk),
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(r_refuse.returncode, 2)
            self.assertIn("Refusing to overwrite", r_refuse.stderr)

            # 3. recover-sidebar --list via unified CLI
            snap = supp / "StorableSidebar.2026-12-21-10-00-00-000.json"
            shutil.copy2(SAMPLE_SIDEBAR, snap)
            r_list = subprocess.run(
                [
                    sys.executable,
                    str(CLI_PATH),
                    "recover-sidebar",
                    "--list",
                    "--support-dir",
                    str(supp),
                    "--backup-dir",
                    str(bk),
                    "--json",
                ],
                text=True,
                capture_output=True,
                check=True,
            )
            out_list = json.loads(r_list.stdout)
            self.assertIsNone(out_list["current"])
            self.assertEqual(len(out_list["candidates"]), 1)
            self.assertEqual(out_list["candidates"][0]["spaces"], 2)

    def test_launch_init_auth_if_missing_and_signed_out_guard_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            supp = root / "Arc"
            bk = root / "backups"
            app = root / "Arc-Offline.app"
            supp.mkdir()
            app.mkdir()

            # 1. Signed-out local auth with no backups + init_auth_if_missing=True -> synthesizes offline auth
            auth_file = supp / "StorableAuthState.json"
            auth_file.write_text('{"version": 1, "session": null}\n', encoding="utf-8")

            with mock.patch("subprocess.run") as m_run:
                res = arc_sync.launch_arc_with_sync(
                    cfg=None,
                    app_path=app,
                    support_dir=supp,
                    backup_root=bk,
                    init_auth_if_missing=True,
                )
            self.assertIn("pre_launch_auth_initialized", res)
            self.assertTrue(rescue.inspect_auth_state(auth_file)["has_valid_session"])
            m_run.assert_called_once()

            # 2. Guard backup restores signed-out StorableAuthState.json automatically via ensure_auth_state_present
            guard = bk / "StorableAuthState.guard.json"
            bk.mkdir(parents=True, exist_ok=True)
            guard.write_bytes(auth_file.read_bytes())
            auth_file.write_text('{"version": 1, "session": null}\n', encoding="utf-8")

            restored_from = arc_sync.ensure_auth_state_present(supp, bk)
            self.assertEqual(restored_from, guard)
            self.assertTrue(rescue.inspect_auth_state(auth_file)["has_valid_session"])

    def test_patch_cli_init_auth_if_missing_flag_and_dry_run_notice(self):
        from tests.test_patcher import build_synthetic_macho_arm64

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            supp = root / "Arc"
            bk = root / "backups"
            supp.mkdir()
            src_app = root / "Arc.app"
            bin_path = src_app / "Contents" / "MacOS" / "Arc"
            bin_path.parent.mkdir(parents=True)
            bin_path.write_bytes(build_synthetic_macho_arm64())

            # Dry-run without --init-auth-if-missing emits auth_notice
            buf1 = io.StringIO()
            with redirect_stdout(buf1):
                rc1 = arc_patch.main(
                    [
                        "patch",
                        str(src_app),
                        "--dry-run",
                        "--support-dir",
                        str(supp),
                        "--backup-dir",
                        str(bk),
                        "--json",
                    ]
                )
            self.assertEqual(rc1, 0)
            out1 = json.loads(buf1.getvalue())
            self.assertIn("auth_notice", out1)
            self.assertFalse((supp / "StorableAuthState.json").exists())

            # Dry-run WITH --init-auth-if-missing previews offline auth without writing
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = arc_patch.main(
                    [
                        "patch",
                        str(src_app),
                        "--dry-run",
                        "--support-dir",
                        str(supp),
                        "--backup-dir",
                        str(bk),
                        "--init-auth-if-missing",
                        "--json",
                    ]
                )
            self.assertEqual(rc2, 0)
            out2 = json.loads(buf2.getvalue())
            self.assertEqual(out2["offline_auth"]["action"], "dry_run")
            self.assertFalse((supp / "StorableAuthState.json").exists())


class TestProcessGuardRescue(unittest.TestCase):
    def test_init_offline_auth_and_recover_sidebar_guard_when_arc_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            supp = root / "Arc"
            bk = root / "backups"
            supp.mkdir()

            active = supp / "StorableSidebar.json"
            orig_active = '{"version": 1, "sidebar": {"containers": []}}\n'
            active.write_text(orig_active, encoding="utf-8")
            snap = supp / "StorableSidebar.2026-12-21-10-00-00-000.json"
            shutil.copy2(SAMPLE_SIDEBAR, snap)

            with mock.patch("patcher.process_guard.find_running_arc_pids", return_value=[4242]):
                # 1. init-offline-auth: blocked without --allow-running, dry-run unaffected
                with self.assertRaises(rescue.RescueError) as ctx_auth:
                    rescue.init_offline_auth(support_dir=supp, backup_root=bk)
                self.assertIn("--allow-running", str(ctx_auth.exception))
                self.assertFalse((supp / "StorableAuthState.json").exists())

                dry_auth = rescue.init_offline_auth(support_dir=supp, backup_root=bk, dry_run=True)
                self.assertEqual(dry_auth["action"], "dry_run")
                self.assertFalse((supp / "StorableAuthState.json").exists())

                # CLI returns exit code 2 without --allow-running, 0 with --allow-running
                buf_err = io.StringIO()
                with mock.patch("sys.stderr", buf_err):
                    rc_blocked = rescue.main(
                        ["init-offline-auth", "--support-dir", str(supp), "--backup-dir", str(bk)]
                    )
                self.assertEqual(rc_blocked, 2)
                self.assertIn("--allow-running", buf_err.getvalue())
                self.assertFalse((supp / "StorableAuthState.json").exists())

                buf_ok = io.StringIO()
                with redirect_stdout(buf_ok):
                    rc_ok = rescue.main(
                        [
                            "init-offline-auth",
                            "--support-dir",
                            str(supp),
                            "--backup-dir",
                            str(bk),
                            "--allow-running",
                            "--json",
                        ]
                    )
                self.assertEqual(rc_ok, 0)
                self.assertTrue((supp / "StorableAuthState.json").exists())

                # 2. recover-sidebar: --list and --dry-run unaffected; --restore blocked until --allow-running
                buf_list = io.StringIO()
                with redirect_stdout(buf_list):
                    rc_list = rescue.main(
                        ["recover-sidebar", "--list", "--support-dir", str(supp), "--backup-dir", str(bk), "--json"]
                    )
                self.assertEqual(rc_list, 0)
                self.assertEqual(len(json.loads(buf_list.getvalue())["candidates"]), 1)

                dry_rec = rescue.restore_sidebar_snapshot("latest", support_dir=supp, backup_root=bk, dry_run=True)
                self.assertEqual(dry_rec["action"], "dry_run")
                self.assertEqual(active.read_text(encoding="utf-8"), orig_active)

                with self.assertRaises(rescue.RescueError) as ctx_rec:
                    rescue.restore_sidebar_snapshot("latest", support_dir=supp, backup_root=bk)
                self.assertIn("--allow-running", str(ctx_rec.exception))
                self.assertEqual(active.read_text(encoding="utf-8"), orig_active)
                self.assertFalse(bk.exists())

                res_rec = rescue.restore_sidebar_snapshot(
                    "latest", support_dir=supp, backup_root=bk, allow_running=True
                )
                self.assertEqual(res_rec["action"], "restored")
                self.assertEqual(active.read_bytes(), snap.read_bytes())


if __name__ == "__main__":
    unittest.main()
