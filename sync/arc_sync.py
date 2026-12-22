#!/usr/bin/env python3
"""Cross-device sync engine for Arc Browser state files (Private GitHub Repo via Git).

Strictly syncs ONLY:
- StorableSidebar.json
- StorableWindows.json
- StorableArchive.json
- StorableAuthState.json
(NEVER touches Chromium User Data / cache / cookies.)

Features:
- Pre-write local backup snapshots before overwriting local state
- Automatic restore of StorableAuthState.json if missing locally
- Conflict-safe timestamped branch & local backup on divergence (never silently discards data)
- `launch` wrapper: pre-launch pull + auth restore -> run Arc-Offline.app -> post-quit push
- macOS LaunchAgent plist generator for periodic background backup pushes
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import plistlib
import shutil
import socket
import stat
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from patcher.process_guard import ensure_arc_not_running

SYNC_FILES: Tuple[str, ...] = (
    "StorableSidebar.json",
    "StorableWindows.json",
    "StorableArchive.json",
    "StorableAuthState.json",
)

DEFAULT_CONFIG_DIR = Path.home() / ".config" / "arc-forever"
DEFAULT_CONFIG_PATH = DEFAULT_CONFIG_DIR / "config.json"
DEFAULT_ARC_SUPPORT = Path.home() / "Library" / "Application Support" / "Arc"
DEFAULT_OFFLINE_APP = Path("/Applications/Arc-Offline.app")


class SyncError(RuntimeError):
    """Raised on configuration or git sync errors."""


def _now_stamp() -> str:
    return _dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def _host_slug() -> str:
    return socket.gethostname().split(".")[0].replace(" ", "-")


def _is_immutable_file(path: Path) -> bool:
    try:
        st = os.stat(path)
        flags = getattr(st, "st_flags", 0)
        return bool(flags & getattr(stat, "UF_IMMUTABLE", 0x00000002))
    except OSError:
        return False


def _write_state_file(dest: Path, content: bytes) -> None:
    """Safely write a state file, handling macOS uchg immutable StorableAuthState.json."""
    if dest.exists() and dest.read_bytes() == content:
        return
    was_immutable = dest.exists() and _is_immutable_file(dest)
    if was_immutable and shutil.which("chflags"):
        subprocess.run(["chflags", "nouchg", str(dest)], check=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_bytes(content)
    os.replace(tmp, dest)
    if was_immutable and shutil.which("chflags"):
        subprocess.run(["chflags", "uchg", str(dest)], check=True)


def load_config(config_path: Optional[Path] = None) -> Dict:
    path = config_path or Path(os.environ.get("ARC_FOREVER_CONFIG", str(DEFAULT_CONFIG_PATH)))
    if not path.exists():
        raise SyncError(
            f"Config file not found: {path}. Run `arc-forever sync init` to create one."
        )
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("backend", "github") != "github":
        raise SyncError(f"Only the 'github' backend is supported: {path}")
    data["backend"] = "github"
    return data


def get_arc_support_dir(cfg: Dict) -> Path:
    return Path(cfg.get("arc_support_dir") or DEFAULT_ARC_SUPPORT).expanduser()


def get_backup_dir(cfg: Dict) -> Path:
    return Path(cfg.get("backup_dir") or (DEFAULT_CONFIG_DIR / "backups")).expanduser()


def get_log_dir(config_path: Optional[Path] = None) -> Path:
    if config_path is not None:
        return Path(config_path).expanduser().parent / "logs"
    return DEFAULT_CONFIG_DIR / "logs"


def snapshot_local_state(support_dir: Path, backup_root: Path, label: str = "pre-sync") -> Optional[Path]:
    """Copy existing local Storable*.json files into a timestamped backup folder."""
    present = [name for name in SYNC_FILES if (support_dir / name).exists()]
    if not present:
        return None
    dest = backup_root / f"{label}-{_now_stamp()}"
    dest.mkdir(parents=True, exist_ok=True)
    for name in present:
        shutil.copy2(support_dir / name, dest / name)
    return dest


def ensure_auth_state_present(
    support_dir: Path,
    backup_root: Path,
    extra_sources: Sequence[Path] = (),
) -> Optional[Path]:
    """If StorableAuthState.json is missing, empty, or signed out locally, auto-restore from guard/backup/repo."""
    from sync.rescue import inspect_auth_state

    auth_dest = support_dir / "StorableAuthState.json"
    if inspect_auth_state(auth_dest)["has_valid_session"]:
        return None

    candidates: List[Path] = [backup_root / "StorableAuthState.guard.json"]
    candidates.extend(extra_sources)
    if backup_root.exists():
        for snap in sorted(backup_root.iterdir(), reverse=True):
            if snap.is_dir():
                candidates.append(snap / "StorableAuthState.json")

    for cand in candidates:
        if cand.exists() and cand.is_file() and inspect_auth_state(cand)["has_valid_session"]:
            _write_state_file(auth_dest, cand.read_bytes())
            return cand
    return None


# -------------------- GitHub (Git) Backend --------------------


def _git(repo_dir: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        text=True,
        capture_output=True,
        check=check,
        env=env,
    )


def _ensure_git_repo(cfg: Dict) -> Tuple[Path, str, str]:
    gh = cfg.get("github") or {}
    repo_url = gh.get("repo_url")
    repo_dir = Path(gh.get("local_repo_dir") or (DEFAULT_CONFIG_DIR / "sync-repo")).expanduser()
    branch = gh.get("branch") or "main"
    if not repo_url:
        raise SyncError("github.repo_url is required in config")

    if not (repo_dir / ".git").exists():
        repo_dir.parent.mkdir(parents=True, exist_ok=True)
        res = subprocess.run(
            ["git", "clone", "--branch", branch, repo_url, str(repo_dir)],
            text=True,
            capture_output=True,
        )
        if res.returncode != 0:
            # Handle empty remote repo: init locally and bind remote
            repo_dir.mkdir(parents=True, exist_ok=True)
            _git(repo_dir, "init", "-b", branch)
            _git(repo_dir, "remote", "add", "origin", repo_url)
    # Ensure git user config exists locally for automated commits
    if not _git(repo_dir, "config", "--get", "user.name", check=False).stdout.strip():
        _git(repo_dir, "config", "user.name", "arc-forever")
    if not _git(repo_dir, "config", "--get", "user.email", check=False).stdout.strip():
        _git(repo_dir, "config", "user.email", "arc-forever@local.invalid")
    return repo_dir, branch, repo_url


def _has_remote_branch(repo_dir: Path, branch: str) -> bool:
    res = _git(repo_dir, "ls-remote", "--heads", "origin", branch, check=False)
    return res.returncode == 0 and bool(res.stdout.strip())


def github_pull(cfg: Dict, allow_running: bool = False) -> Dict:
    ensure_arc_not_running("sync pull", allow_running=allow_running, error_cls=SyncError)
    support_dir = get_arc_support_dir(cfg)
    backup_root = get_backup_dir(cfg)
    repo_dir, branch, _url = _ensure_git_repo(cfg)

    restored_from = ensure_auth_state_present(
        support_dir, backup_root, extra_sources=[repo_dir / "StorableAuthState.json"]
    )

    if not _has_remote_branch(repo_dir, branch):
        return {
            "backend": "github",
            "action": "pull",
            "status": "remote_empty",
            "restored_auth_from": str(restored_from) if restored_from else None,
        }

    _git(repo_dir, "fetch", "origin", branch)
    # Check if local HEAD exists and diverged from origin/<branch>
    head_check = _git(repo_dir, "rev-parse", "--verify", "HEAD", check=False)
    conflict_branch = None
    if head_check.returncode == 0:
        counts = _git(repo_dir, "rev-list", "--left-right", "--count", f"HEAD...origin/{branch}", check=False)
        if counts.returncode == 0 and counts.stdout.strip():
            ahead, behind = [int(x) for x in counts.stdout.strip().split()]
            if ahead > 0 and behind > 0:
                conflict_branch = f"conflict/{_host_slug()}-{_now_stamp()}"
                _git(repo_dir, "branch", conflict_branch, "HEAD")
                _git(repo_dir, "reset", "--hard", f"origin/{branch}")
            elif behind > 0:
                _git(repo_dir, "merge", "--ff-only", f"origin/{branch}")
    else:
        _git(repo_dir, "checkout", "-B", branch, f"origin/{branch}")

    # Backup current local state BEFORE writing pulled files
    backup_path = snapshot_local_state(support_dir, backup_root, label="pre-pull")
    written: List[str] = []
    for name in SYNC_FILES:
        src = repo_dir / name
        if src.exists():
            _write_state_file(support_dir / name, src.read_bytes())
            written.append(name)

    if not restored_from:
        restored_from = ensure_auth_state_present(
            support_dir, backup_root, extra_sources=[repo_dir / "StorableAuthState.json"]
        )

    return {
        "backend": "github",
        "action": "pull",
        "status": "conflict_branched" if conflict_branch else "ok",
        "conflict_branch": conflict_branch,
        "backup_dir": str(backup_path) if backup_path else None,
        "written": written,
        "restored_auth_from": str(restored_from) if restored_from else None,
    }


def github_push(cfg: Dict, message: Optional[str] = None, force: bool = False) -> Dict:
    support_dir = get_arc_support_dir(cfg)
    backup_root = get_backup_dir(cfg)
    repo_dir, branch, _url = _ensure_git_repo(cfg)

    restored_from = ensure_auth_state_present(
        support_dir, backup_root, extra_sources=[repo_dir / "StorableAuthState.json"]
    )

    sidebar_src = support_dir / "StorableSidebar.json"
    forced_empty_sidebar = False
    if sidebar_src.exists():
        from sync.rescue import inspect_sidebar_file

        sb_check = inspect_sidebar_file(sidebar_src, source="current")
        if not sb_check.valid_json or not sb_check.valid_sidebar:
            raise SyncError(
                f"Refusing to push corrupted or invalid StorableSidebar.json ({sidebar_src}): "
                f"{sb_check.error or 'invalid sidebar schema'}. "
                "Run `arc-forever recover-sidebar --list` to restore an intact snapshot."
            )
        if not sb_check.is_intact:
            remote_sb = repo_dir / "StorableSidebar.json"
            remote_intact = (
                remote_sb.exists()
                and inspect_sidebar_file(remote_sb, source="remote").is_intact
            )
            if not force:
                extra = (
                    " (sync repo currently holds an intact StorableSidebar.json that would be overwritten)"
                    if remote_intact
                    else ""
                )
                raise SyncError(
                    f"Refusing to push empty StorableSidebar.json ({sidebar_src}: "
                    f"spaces={sb_check.spaces}, pinned={sb_check.pinned_tabs}){extra}. "
                    "Run `arc-forever recover-sidebar --list` to recover a backup, or pass `--force` to push anyway."
                )
            forced_empty_sidebar = True

    copied: List[str] = []
    for name in SYNC_FILES:
        src = support_dir / name
        if src.exists():
            shutil.copy2(src, repo_dir / name)
            copied.append(name)

    if not copied:
        raise SyncError(f"No Arc state files found to push in {support_dir}")

    _git(repo_dir, "add", *copied)
    diff_res = _git(repo_dir, "diff", "--cached", "--quiet", check=False)
    head_exists = _git(repo_dir, "rev-parse", "--verify", "HEAD", check=False).returncode == 0
    committed = False
    if diff_res.returncode != 0 or not head_exists:
        msg = message or f"sync({_host_slug()}): {_now_stamp()}"
        _git(repo_dir, "commit", "-m", msg)
        committed = True

    push_res = _git(repo_dir, "push", "-u", "origin", branch, check=False)
    if push_res.returncode != 0:
        # Remote moved ahead! Preserve local commit on a timestamped conflict branch & backup.
        backup_path = snapshot_local_state(support_dir, backup_root, label="push-conflict")
        conflict_branch = f"conflict/{_host_slug()}-{_now_stamp()}"
        _git(repo_dir, "branch", conflict_branch, "HEAD")
        conflict_push = _git(repo_dir, "push", "-u", "origin", conflict_branch, check=False)
        res_conflict = {
            "backend": "github",
            "action": "push",
            "status": "conflict",
            "conflict_branch": conflict_branch,
            "conflict_branch_pushed": conflict_push.returncode == 0,
            "backup_dir": str(backup_path) if backup_path else None,
            "stderr": push_res.stderr.strip(),
            "restored_auth_from": str(restored_from) if restored_from else None,
        }
        if forced_empty_sidebar:
            res_conflict["forced_empty_sidebar"] = True
        return res_conflict

    res_ok: Dict = {
        "backend": "github",
        "action": "push",
        "status": "pushed" if committed else "up_to_date",
        "files": copied,
        "restored_auth_from": str(restored_from) if restored_from else None,
    }
    if forced_empty_sidebar:
        res_ok["forced_empty_sidebar"] = True
    return res_ok


# -------------------- Unified Dispatch & Launch Wrapper --------------------


def do_pull(cfg: Dict, allow_running: bool = False) -> Dict:
    return github_pull(cfg, allow_running=allow_running)


def do_push(cfg: Dict, message: Optional[str] = None, force: bool = False) -> Dict:
    return github_push(cfg, message=message, force=force)


def launch_arc_with_sync(
    cfg: Optional[Dict] = None,
    app_path: Path = DEFAULT_OFFLINE_APP,
    support_dir: Optional[Path] = None,
    backup_root: Optional[Path] = None,
    init_auth_if_missing: bool = False,
    allow_running: bool = False,
) -> Dict:
    """Pre-launch pull + auth restore -> run Arc-Offline.app -> post-quit push."""
    from sync.rescue import init_auth_if_needed, inspect_auth_state

    ensure_arc_not_running("launch", allow_running=allow_running, error_cls=SyncError)

    s_dir = support_dir or (get_arc_support_dir(cfg) if cfg else DEFAULT_ARC_SUPPORT)
    b_dir = backup_root or (get_backup_dir(cfg) if cfg else (DEFAULT_CONFIG_DIR / "backups"))
    result: Dict = {"app": str(app_path)}

    restored = ensure_auth_state_present(s_dir, b_dir)
    if restored:
        result["pre_launch_auth_restored"] = str(restored)

    if cfg is not None:
        try:
            result["pre_launch_pull"] = do_pull(cfg, allow_running=allow_running)
        except Exception as exc:
            result["pre_launch_pull_warning"] = str(exc)

    auth_info = inspect_auth_state(s_dir / "StorableAuthState.json")
    if not auth_info["has_valid_session"]:
        if init_auth_if_missing:
            result["pre_launch_auth_initialized"] = init_auth_if_needed(
                support_dir=s_dir,
                backup_root=b_dir,
                allow_running=allow_running,
            )
        else:
            result["auth_warning"] = (
                f"StorableAuthState.json is {auth_info['status']}; "
                "run `arc-forever init-offline-auth --lock` or pass `--init-auth-if-missing`."
            )

    if not app_path.exists():
        raise SyncError(f"Offline Arc bundle not found: {app_path}")

    subprocess.run(["open", "-W", "-a", str(app_path)], check=True)

    if cfg is not None:
        try:
            result["post_quit_push"] = do_push(cfg, message=f"post-quit({_host_slug()})")
        except Exception as exc:
            result["post_quit_push_warning"] = str(exc)

    return result


def render_launchagent_plist(
    cli_path: str,
    interval_seconds: int = 1800,
    config_path: Optional[str] = None,
    label: str = "io.arc-forever.sync",
    log_dir: Optional[Path] = None,
) -> bytes:
    """Generate a macOS LaunchAgent plist for periodic background backup pushes."""
    args = [cli_path, "sync"]
    if config_path:
        args.extend(["--config", config_path])
    args.append("push")
    resolved_log_dir = (
        Path(log_dir).expanduser()
        if log_dir is not None
        else get_log_dir(Path(config_path) if config_path else None)
    )
    payload = {
        "Label": label,
        "ProgramArguments": args,
        "StartInterval": int(interval_seconds),
        "RunAtLoad": True,
        "StandardOutPath": str(resolved_log_dir / "sync.out.log"),
        "StandardErrorPath": str(resolved_log_dir / "sync.err.log"),
        "EnvironmentVariables": {
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
        },
    }
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML)


def write_sample_config(
    config_path: Path,
    url: str,
    branch: str = "main",
    support_dir: Optional[str] = None,
    backup_dir: Optional[str] = None,
    local_repo_dir: Optional[str] = None,
) -> Path:
    config_path.parent.mkdir(parents=True, exist_ok=True)
    get_log_dir(config_path).mkdir(parents=True, exist_ok=True)
    supp = str(Path(support_dir).expanduser()) if support_dir else str(DEFAULT_ARC_SUPPORT)
    bk = str(Path(backup_dir).expanduser()) if backup_dir else str(DEFAULT_CONFIG_DIR / "backups")
    repo_dir = str(Path(local_repo_dir).expanduser()) if local_repo_dir else str(DEFAULT_CONFIG_DIR / "sync-repo")
    cfg = {
        "backend": "github",
        "arc_support_dir": supp,
        "backup_dir": bk,
        "github": {
            "repo_url": url,
            "branch": branch,
            "local_repo_dir": repo_dir,
        },
    }
    config_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    os.chmod(config_path, 0o600)
    return config_path


def build_arg_parser() -> argparse.ArgumentParser:
    # Shared parent lets --config be placed either before OR after the subcommand
    # (including top-level `arc-forever launch --config ...`).
    cfg_parent = argparse.ArgumentParser(add_help=False)
    cfg_parent.add_argument(
        "--config",
        default=argparse.SUPPRESS,
        help="Path to config.json (default ~/.config/arc-forever/config.json)",
    )

    p = argparse.ArgumentParser(description="Arc Forever cross-device sync CLI (Private GitHub Repo)")
    p.add_argument("--config", default=None, help="Path to config.json (default ~/.config/arc-forever/config.json)")
    sub = p.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", parents=[cfg_parent], help="Create ~/.config/arc-forever/config.json")
    p_init.add_argument("--backend", choices=("github",), default="github", help="Sync backend (github)")
    p_init.add_argument("--url", required=True, help="Private GitHub repo SSH/HTTPS URL")
    p_init.add_argument("--branch", default="main", help="Git branch (default main)")
    p_init.add_argument("--support-dir", default=None, help="Arc support dir (default ~/Library/Application Support/Arc)")
    p_init.add_argument("--backup-dir", default=None, help="Local backup dir (default ~/.config/arc-forever/backups)")
    p_init.add_argument("--local-repo-dir", default=None, help="Local git working clone dir")

    p_pull = sub.add_parser("pull", parents=[cfg_parent], help="Pull remote state files into Arc support directory (with backup)")
    p_pull.add_argument(
        "--allow-running",
        action="store_true",
        help="Allow pulling even if Arc / Arc Offline is currently running",
    )

    p_push = sub.add_parser("push", parents=[cfg_parent], help="Push local Arc state files to remote")
    p_push.add_argument("-m", "--message", help="Sync commit message")
    p_push.add_argument(
        "--force",
        action="store_true",
        help="Allow pushing an empty StorableSidebar.json (corrupted JSON is still refused)",
    )

    p_launch = sub.add_parser("launch", parents=[cfg_parent], help="Pull + restore auth -> launch Arc-Offline.app -> push on quit")
    p_launch.add_argument("--app", default=str(DEFAULT_OFFLINE_APP))
    p_launch.add_argument("--no-sync", action="store_true", help="Skip pull/push; only guard auth and launch")
    p_launch.add_argument("--support-dir", default=None, help="Override Arc support dir")
    p_launch.add_argument("--backup-dir", default=None, help="Override local backup dir")
    p_launch.add_argument(
        "--init-auth-if-missing",
        action="store_true",
        help="Synthesize local StorableAuthState.json if missing, empty, or signed out",
    )
    p_launch.add_argument(
        "--allow-running",
        action="store_true",
        help="Allow launching even if Arc / Arc Offline is already running",
    )

    p_la = sub.add_parser("launchagent", parents=[cfg_parent], help="Generate macOS LaunchAgent plist for periodic push")
    p_la.add_argument("--interval", type=int, default=1800, help="Sync interval in seconds (default 1800)")
    p_la.add_argument("--cli-path", default=str(Path(__file__).resolve().parent.parent / "bin" / "arc-forever"))
    p_la.add_argument("--output", help="Write plist to file (otherwise print to stdout)")
    p_la.add_argument("--dry-run", action="store_true", help="Print plist without creating files or log directories")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    cfg_arg = getattr(args, "config", None)
    cfg_path = Path(cfg_arg) if cfg_arg else Path(os.environ.get("ARC_FOREVER_CONFIG", str(DEFAULT_CONFIG_PATH)))

    try:
        if args.command == "init":
            out = write_sample_config(
                cfg_path,
                url=args.url,
                branch=args.branch,
                support_dir=args.support_dir,
                backup_dir=args.backup_dir,
                local_repo_dir=args.local_repo_dir,
            )
            print(f"Config written to {out} (mode 0600)")
            return 0
        if args.command == "pull":
            print(json.dumps(do_pull(load_config(cfg_path), allow_running=args.allow_running), indent=2))
            return 0
        if args.command == "push":
            print(json.dumps(do_push(load_config(cfg_path), message=args.message, force=args.force), indent=2))
            return 0
        if args.command == "launch":
            cfg = None if args.no_sync else (load_config(cfg_path) if cfg_path.exists() else None)
            print(
                json.dumps(
                    launch_arc_with_sync(
                        cfg=cfg,
                        app_path=Path(args.app),
                        support_dir=Path(args.support_dir) if args.support_dir else None,
                        backup_root=Path(args.backup_dir) if args.backup_dir else None,
                        init_auth_if_missing=args.init_auth_if_missing,
                        allow_running=args.allow_running,
                    ),
                    indent=2,
                )
            )
            return 0
        if args.command == "launchagent":
            log_dir = get_log_dir(cfg_path)
            plist_bytes = render_launchagent_plist(
                cli_path=args.cli_path,
                interval_seconds=args.interval,
                config_path=cfg_arg,
                log_dir=log_dir,
            )
            if args.dry_run:
                sys.stdout.buffer.write(plist_bytes)
                return 0
            if args.output:
                log_dir.mkdir(parents=True, exist_ok=True)
                out = Path(args.output)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(plist_bytes)
                print(f"LaunchAgent written to {out}")
            else:
                log_dir.mkdir(parents=True, exist_ok=True)
                sys.stdout.buffer.write(plist_bytes)
            return 0
    except SyncError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
