import json
import plistlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
