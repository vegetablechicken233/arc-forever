import io
import json
import plistlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sync import arc_sync

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def _seed_support_dir(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    mapping = {
        "sample_sidebar.json": "StorableSidebar.json",
        "sample_windows.json": "StorableWindows.json",
        "sample_archive.json": "StorableArchive.json",
        "sample_auth.json": "StorableAuthState.json",
    }
    for src, dst in mapping.items():
        shutil.copy2(FIXTURES_DIR / src, target / dst)


class TestGitHubSyncRoundTrip(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("patcher.process_guard.find_running_arc_pids", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_github_push_pull_conflict_and_auth_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bare_repo = root / "remote.git"
            subprocess.run(["git", "init", "--bare", "-b", "main", str(bare_repo)], check=True, capture_output=True)

            dev_a_supp = root / "devA" / "Arc"
            dev_b_supp = root / "devB" / "Arc"
            _seed_support_dir(dev_a_supp)
            dev_b_supp.mkdir(parents=True)

            cfg_a = {
                "backend": "github",
                "arc_support_dir": str(dev_a_supp),
                "backup_dir": str(root / "devA" / "backups"),
                "github": {"repo_url": str(bare_repo), "branch": "main", "local_repo_dir": str(root / "devA" / "repo")},
            }
            cfg_b = {
                "backend": "github",
                "arc_support_dir": str(dev_b_supp),
                "backup_dir": str(root / "devB" / "backups"),
                "github": {"repo_url": str(bare_repo), "branch": "main", "local_repo_dir": str(root / "devB" / "repo")},
            }

            # 1. Device A pushes initial state
            res_push = arc_sync.do_push(cfg_a, message="initial")
            self.assertEqual(res_push["status"], "pushed")

            # 2. Device B pulls into empty support dir
            res_pull = arc_sync.do_pull(cfg_b)
            self.assertEqual(res_pull["status"], "ok")
            self.assertTrue((dev_b_supp / "StorableSidebar.json").exists())
            self.assertTrue((dev_b_supp / "StorableAuthState.json").exists())

            # 3. Simulate missing StorableAuthState.json on Device B -> auto-restore!
            (dev_b_supp / "StorableAuthState.json").unlink()
            res_pull2 = arc_sync.do_pull(cfg_b)
            self.assertIsNotNone(res_pull2["restored_auth_from"])
            self.assertTrue((dev_b_supp / "StorableAuthState.json").exists())

            # 4. Concurrent edits on A and B -> conflict-safe branch & backup (never silent overwrite!)
            (dev_a_supp / "StorableWindows.json").write_text('{"version": 1, "lastFocusedSpaceID": "SP-A"}\n', encoding="utf-8")
            self.assertEqual(arc_sync.do_push(cfg_a, message="edit-A")["status"], "pushed")

            (dev_b_supp / "StorableWindows.json").write_text('{"version": 1, "lastFocusedSpaceID": "SP-B"}\n', encoding="utf-8")
            conflict_res = arc_sync.do_push(cfg_b, message="edit-B")
            self.assertEqual(conflict_res["status"], "conflict")
            self.assertTrue(conflict_res["conflict_branch"].startswith("conflict/"))
            self.assertTrue(conflict_res["conflict_branch_pushed"])
            self.assertIsNotNone(conflict_res["backup_dir"])

    def test_launchagent_plist_generation(self):
        raw = arc_sync.render_launchagent_plist("/usr/local/bin/arc-forever", interval_seconds=900)
        parsed = plistlib.loads(raw)
        self.assertEqual(parsed["Label"], "io.arc-forever.sync")
        self.assertEqual(parsed["StartInterval"], 900)
        self.assertEqual(parsed["ProgramArguments"], ["/usr/local/bin/arc-forever", "sync", "push"])

        raw_cfg = arc_sync.render_launchagent_plist(
            "/usr/local/bin/arc-forever", interval_seconds=600, config_path="/tmp/custom.json"
        )
        parsed_cfg = plistlib.loads(raw_cfg)
        self.assertEqual(
            parsed_cfg["ProgramArguments"],
            ["/usr/local/bin/arc-forever", "sync", "--config", "/tmp/custom.json", "push"],
        )

    def test_cli_config_and_default_github_backend(self):
        parser = arc_sync.build_arg_parser()
        a1 = parser.parse_args(["--config", "/tmp/a.json", "push"])
        self.assertEqual(a1.config, "/tmp/a.json")
        a2 = parser.parse_args(["push", "--config", "/tmp/b.json"])
        self.assertEqual(a2.config, "/tmp/b.json")
        a3 = parser.parse_args(["launch", "--config", "/tmp/c.json", "--no-sync"])
        self.assertEqual(a3.config, "/tmp/c.json")
        self.assertTrue(a3.no_sync)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "cfg.json"
            # --backend is optional and defaults to github
            rc = arc_sync.main(
                [
                    "init",
                    "--config",
                    str(cfg_path),
                    "--url",
                    "/tmp/bare.git",
                    "--support-dir",
                    f"{tmp}/arc",
                    "--backup-dir",
                    f"{tmp}/bk",
                    "--local-repo-dir",
                    f"{tmp}/repo",
                ]
            )
            self.assertEqual(rc, 0)
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(cfg["backend"], "github")
            self.assertEqual(cfg["arc_support_dir"], f"{tmp}/arc")
            self.assertEqual(cfg["backup_dir"], f"{tmp}/bk")
            self.assertEqual(cfg["github"]["local_repo_dir"], f"{tmp}/repo")

            # Reject obsolete non-github backend cleanly
            bad_cfg = Path(tmp) / "bad.json"
            bad_cfg.write_text(json.dumps({"backend": "http", "http": {"url": "https://example.com"}}), encoding="utf-8")
            with self.assertRaises(arc_sync.SyncError):
                arc_sync.load_config(bad_cfg)

    def test_push_blocks_corrupted_and_empty_sidebar_without_polluting_remote(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bare_repo = root / "remote.git"
            subprocess.run(["git", "init", "--bare", "-b", "main", str(bare_repo)], check=True, capture_output=True)

            supp = root / "Arc"
            _seed_support_dir(supp)
            local_repo = root / "sync-repo"
            cfg = {
                "backend": "github",
                "arc_support_dir": str(supp),
                "backup_dir": str(root / "backups"),
                "github": {"repo_url": str(bare_repo), "branch": "main", "local_repo_dir": str(local_repo)},
            }

            # Initial healthy push
            res0 = arc_sync.do_push(cfg, message="healthy")
            self.assertEqual(res0["status"], "pushed")
            orig_head = subprocess.run(
                ["git", "-C", str(bare_repo), "rev-parse", "main"],
                text=True,
                capture_output=True,
                check=True,
            ).stdout.strip()
            orig_repo_sidebar = (local_repo / "StorableSidebar.json").read_bytes()

            # 1. Corrupted JSON -> refused even with force=True, remote & sync-repo untouched
            (supp / "StorableSidebar.json").write_text("{corrupted-half-written", encoding="utf-8")
            with self.assertRaises(arc_sync.SyncError) as ctx_corrupt:
                arc_sync.do_push(cfg)
            self.assertIn("corrupted", str(ctx_corrupt.exception).lower())
            with self.assertRaises(arc_sync.SyncError):
                arc_sync.do_push(cfg, force=True)

            head_after_corrupt = subprocess.run(
                ["git", "-C", str(bare_repo), "rev-parse", "main"],
                text=True,
                capture_output=True,
                check=True,
            ).stdout.strip()
            self.assertEqual(head_after_corrupt, orig_head)
            self.assertEqual((local_repo / "StorableSidebar.json").read_bytes(), orig_repo_sidebar)

            # 2. Valid JSON but invalid sidebar schema -> refused even with force=True
            (supp / "StorableSidebar.json").write_text('{"unrelated": true}\n', encoding="utf-8")
            with self.assertRaises(arc_sync.SyncError):
                arc_sync.do_push(cfg)
            with self.assertRaises(arc_sync.SyncError):
                arc_sync.do_push(cfg, force=True)

            # 3. Empty sidebar shell -> refused by default, remote untouched
            empty_shell = '{"version": 1, "sidebar": {"containers": []}}\n'
            (supp / "StorableSidebar.json").write_text(empty_shell, encoding="utf-8")
            with self.assertRaises(arc_sync.SyncError) as ctx_empty:
                arc_sync.do_push(cfg)
            self.assertIn("empty", str(ctx_empty.exception).lower())
            self.assertIn("--force", str(ctx_empty.exception))

            head_after_empty = subprocess.run(
                ["git", "-C", str(bare_repo), "rev-parse", "main"],
                text=True,
                capture_output=True,
                check=True,
            ).stdout.strip()
            self.assertEqual(head_after_empty, orig_head)
            self.assertEqual((local_repo / "StorableSidebar.json").read_bytes(), orig_repo_sidebar)

            # 4. Empty sidebar shell with --force -> explicitly allowed
            res_forced = arc_sync.do_push(cfg, message="force-empty", force=True)
            self.assertEqual(res_forced["status"], "pushed")
            self.assertTrue(res_forced.get("forced_empty_sidebar"))
            head_after_force = subprocess.run(
                ["git", "-C", str(bare_repo), "rev-parse", "main"],
                text=True,
                capture_output=True,
                check=True,
            ).stdout.strip()
            self.assertNotEqual(head_after_force, orig_head)

    def test_launchagent_and_init_create_logs_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # sync init creates sibling logs directory
            init_cfg = root / "init-cfg" / "config.json"
            rc_init = arc_sync.main(["init", "--config", str(init_cfg), "--url", "/tmp/bare.git"])
            self.assertEqual(rc_init, 0)
            self.assertTrue((root / "init-cfg" / "logs").is_dir())

            # sync launchagent --output creates logs directory and wires StandardOutPath/StandardErrorPath
            la_cfg = root / "la-cfg" / "config.json"
            la_plist = root / "agents" / "io.arc-forever.sync.plist"
            rc_la = arc_sync.main(
                ["launchagent", "--config", str(la_cfg), "--output", str(la_plist)]
            )
            self.assertEqual(rc_la, 0)
            self.assertTrue((root / "la-cfg" / "logs").is_dir())
            parsed = plistlib.loads(la_plist.read_bytes())
            self.assertEqual(parsed["StandardOutPath"], str(root / "la-cfg" / "logs" / "sync.out.log"))
            self.assertEqual(parsed["StandardErrorPath"], str(root / "la-cfg" / "logs" / "sync.err.log"))

            # sync launchagent --dry-run does NOT create logs directory
            dry_cfg = root / "dry-cfg" / "config.json"
            buf = io.BytesIO()
            fake_stdout = type("FakeStdout", (), {"buffer": buf})()
            with mock.patch("sys.stdout", fake_stdout):
                rc_dry = arc_sync.main(["launchagent", "--config", str(dry_cfg), "--dry-run"])
            self.assertEqual(rc_dry, 0)
            self.assertFalse((root / "dry-cfg" / "logs").exists())
            parsed_dry = plistlib.loads(buf.getvalue())
            self.assertEqual(parsed_dry["StandardOutPath"], str(root / "dry-cfg" / "logs" / "sync.out.log"))

    def test_process_guard_for_pull_push_and_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bare_repo = root / "remote.git"
            subprocess.run(["git", "init", "--bare", "-b", "main", str(bare_repo)], check=True, capture_output=True)

            supp_a = root / "devA" / "Arc"
            supp_b = root / "devB" / "Arc"
            _seed_support_dir(supp_a)
            _seed_support_dir(supp_b)
            sentinel_win = '{"version": 1, "lastFocusedSpaceID": "LOCAL-SENTINEL"}\n'
            (supp_b / "StorableWindows.json").write_text(sentinel_win, encoding="utf-8")

            cfg_a = {
                "backend": "github",
                "arc_support_dir": str(supp_a),
                "backup_dir": str(root / "devA" / "backups"),
                "github": {"repo_url": str(bare_repo), "branch": "main", "local_repo_dir": str(root / "devA" / "repo")},
            }
            cfg_b = {
                "backend": "github",
                "arc_support_dir": str(supp_b),
                "backup_dir": str(root / "devB" / "backups"),
                "github": {"repo_url": str(bare_repo), "branch": "main", "local_repo_dir": str(root / "devB" / "repo")},
            }

            # Simulate running Arc process
            with mock.patch("patcher.process_guard.find_running_arc_pids", return_value=[9999]):
                # 1. sync push MUST NOT be blocked while Arc is running (LaunchAgent background push)
                res_push = arc_sync.do_push(cfg_a, message="push-while-running")
                self.assertEqual(res_push["status"], "pushed")

                # 2. sync pull MUST be blocked while Arc is running and leave local files untouched
                with self.assertRaises(arc_sync.SyncError) as ctx_pull:
                    arc_sync.do_pull(cfg_b)
                self.assertIn("--allow-running", str(ctx_pull.exception))
                self.assertEqual((supp_b / "StorableWindows.json").read_text(encoding="utf-8"), sentinel_win)

                # 3. sync pull --allow-running succeeds
                res_pull = arc_sync.do_pull(cfg_b, allow_running=True)
                self.assertEqual(res_pull["status"], "ok")
                self.assertNotEqual((supp_b / "StorableWindows.json").read_text(encoding="utf-8"), sentinel_win)

                # 4. launch MUST be blocked while Arc is running unless allow_running=True
                app = root / "Arc-Offline.app"
                app.mkdir()
                with mock.patch("subprocess.run") as m_open:
                    with self.assertRaises(arc_sync.SyncError) as ctx_launch:
                        arc_sync.launch_arc_with_sync(
                            cfg=None,
                            app_path=app,
                            support_dir=supp_b,
                            backup_root=root / "devB" / "backups",
                        )
                    self.assertIn("--allow-running", str(ctx_launch.exception))
                    m_open.assert_not_called()

                    res_launch = arc_sync.launch_arc_with_sync(
                        cfg=None,
                        app_path=app,
                        support_dir=supp_b,
                        backup_root=root / "devB" / "backups",
                        allow_running=True,
                    )
                    self.assertEqual(res_launch["app"], str(app))
                    m_open.assert_called_once()

        # Verify CLI parser flags
        parser = arc_sync.build_arg_parser()
        self.assertTrue(parser.parse_args(["pull", "--allow-running"]).allow_running)
        self.assertTrue(parser.parse_args(["push", "--force"]).force)
        self.assertTrue(parser.parse_args(["launch", "--allow-running"]).allow_running)


if __name__ == "__main__":
    unittest.main()
