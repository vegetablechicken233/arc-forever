#!/usr/bin/env python3
"""Post-shutdown rescue utilities for Arc Browser.

Provides two standalone rescue commands for users who were already signed out by
Arc's shutdown, reinstalled an older Arc build from scratch, or had their active
StorableSidebar.json wiped:

- `init-offline-auth`: Synthesizes a valid local StorableAuthState.json matching
  Arc's exact Swift Codable schema (version=1, Apple NSDate reference-date
  createdAt float) when missing, empty, or signed out (session: null). Refuses
  to overwrite an existing valid session unless --force is passed, and always
  creates a timestamped backup first.
- `recover-sidebar`: Scans Arc's automatic dated sidebar snapshots
  (StorableSidebar.*.json) and ~/.config/arc-forever/backups/**/StorableSidebar.json,
  validates each via sidebar_parser, prints a ranked recovery table, and safely
  restores a chosen intact snapshot with an automatic pre-restore backup.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as _dt
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from patcher.process_guard import ensure_arc_not_running
from sync.sidebar_parser import APPLE_EPOCH_OFFSET, parse_sidebar

DEFAULT_ARC_SUPPORT = Path.home() / "Library" / "Application Support" / "Arc"
DEFAULT_BACKUP_ROOT = Path.home() / ".config" / "arc-forever" / "backups"

AUTH_STATE_VERSION = 1
DEFAULT_OFFLINE_NAME = "Local User"
DEFAULT_OFFLINE_EMAIL = "offline@arc.local"

SNAPSHOT_TIMESTAMP_RE = re.compile(
    r"^StorableSidebar\.(\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2}(?:-\d{3})?)\.json$"
)


class RescueError(RuntimeError):
    """Raised when a rescue operation is refused or cannot safely proceed."""


def _now_stamp() -> str:
    return _dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def _make_unique_backup_dir(backup_root: Path, prefix: str) -> Path:
    base = f"{prefix}-{_now_stamp()}"
    cand = backup_root / base
    idx = 1
    while cand.exists():
        cand = backup_root / f"{base}-{idx}"
        idx += 1
    cand.mkdir(parents=True, exist_ok=True)
    return cand


def _is_immutable_file(path: Path) -> bool:
    try:
        st = os.stat(path)
        flags = getattr(st, "st_flags", 0)
        return bool(flags & getattr(stat, "UF_IMMUTABLE", 0x00000002))
    except OSError:
        return False


def _safe_write_bytes(dest: Path, content: bytes, mode: Optional[int] = None) -> None:
    """Atomically write bytes to dest, temporarily clearing macOS uchg if set."""
    was_immutable = dest.exists() and _is_immutable_file(dest)
    if was_immutable and shutil.which("chflags"):
        subprocess.run(["chflags", "nouchg", str(dest)], check=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(content)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, dest)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise


def _format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


# -------------------- Offline Auth Synthesis --------------------


def apple_reference_timestamp(unix_ts: Optional[float] = None) -> float:
    """Return Apple NSDate / Swift Date timeIntervalSinceReferenceDate (epoch 2001-01-01T00:00:00Z)."""
    ts = time.time() if unix_ts is None else float(unix_ts)
    return ts - float(APPLE_EPOCH_OFFSET)


def generate_offline_user_id() -> str:
    """Generate a 28-character local-only offline user ID."""
    return f"offline-{uuid.uuid4().hex[:20]}"


def build_offline_auth_payload(
    name: str = DEFAULT_OFFLINE_NAME,
    email: str = DEFAULT_OFFLINE_EMAIL,
    user_id: Optional[str] = None,
    created_at: Optional[float] = None,
) -> Dict[str, Any]:
    """Build a StorableAuthState.json payload matching Arc's verified Codable schema."""
    return {
        "version": AUTH_STATE_VERSION,
        "session": {
            "user": {
                "name": name,
                "avatarUrl": "",
                "id": user_id or generate_offline_user_id(),
                "email": email,
                "createdAt": apple_reference_timestamp() if created_at is None else float(created_at),
            },
            "finishedOnboarding": True,
            "wasExistingUser": True,
        },
    }


def inspect_auth_state(auth_path: Path) -> Dict[str, Any]:
    """Inspect StorableAuthState.json read-only without exposing user PII."""
    if not auth_path.exists():
        return {
            "path": str(auth_path),
            "exists": False,
            "status": "missing",
            "has_valid_session": False,
            "version": None,
            "size_bytes": 0,
            "detail": "File does not exist",
        }

    try:
        raw_bytes = auth_path.read_bytes()
    except OSError as exc:
        return {
            "path": str(auth_path),
            "exists": True,
            "status": "corrupted",
            "has_valid_session": False,
            "version": None,
            "size_bytes": 0,
            "detail": f"Unreadable file: {exc}",
        }

    size_bytes = len(raw_bytes)
    text = raw_bytes.decode("utf-8", errors="replace").strip()
    if not text:
        return {
            "path": str(auth_path),
            "exists": True,
            "status": "empty",
            "has_valid_session": False,
            "version": None,
            "size_bytes": size_bytes,
            "detail": "File is empty",
        }

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return {
            "path": str(auth_path),
            "exists": True,
            "status": "corrupted",
            "has_valid_session": False,
            "version": None,
            "size_bytes": size_bytes,
            "detail": f"Invalid JSON: {exc.msg}",
        }

    if not isinstance(data, dict):
        return {
            "path": str(auth_path),
            "exists": True,
            "status": "corrupted",
            "has_valid_session": False,
            "version": None,
            "size_bytes": size_bytes,
            "detail": "Top-level JSON value is not an object",
        }

    version = data.get("version")
    session = data.get("session")
    if session is None:
        return {
            "path": str(auth_path),
            "exists": True,
            "status": "signed_out",
            "has_valid_session": False,
            "version": version if isinstance(version, int) else None,
            "size_bytes": size_bytes,
            "detail": "Signed out (session is null)",
        }

    if not isinstance(session, dict):
        return {
            "path": str(auth_path),
            "exists": True,
            "status": "corrupted",
            "has_valid_session": False,
            "version": version if isinstance(version, int) else None,
            "size_bytes": size_bytes,
            "detail": "Field 'session' is not an object",
        }

    if len(session) == 0 or ("user" in session and session["user"] is None):
        return {
            "path": str(auth_path),
            "exists": True,
            "status": "signed_out",
            "has_valid_session": False,
            "version": version if isinstance(version, int) else None,
            "size_bytes": size_bytes,
            "detail": "Signed out (empty session)",
        }

    return {
        "path": str(auth_path),
        "exists": True,
        "status": "valid",
        "has_valid_session": True,
        "version": version if isinstance(version, int) else None,
        "size_bytes": size_bytes,
        "detail": "Valid session present",
    }


def init_offline_auth(
    support_dir: Path = DEFAULT_ARC_SUPPORT,
    backup_root: Path = DEFAULT_BACKUP_ROOT,
    name: str = DEFAULT_OFFLINE_NAME,
    email: str = DEFAULT_OFFLINE_EMAIL,
    user_id: Optional[str] = None,
    lock: bool = False,
    force: bool = False,
    dry_run: bool = False,
    allow_running: bool = False,
) -> Dict[str, Any]:
    """Synthesize a local StorableAuthState.json with backup and overwrite safeguards."""
    support_dir = Path(support_dir).expanduser()
    backup_root = Path(backup_root).expanduser()
    auth_path = support_dir / "StorableAuthState.json"
    info = inspect_auth_state(auth_path)

    if info["has_valid_session"] and not force:
        raise RescueError(
            f"Refusing to overwrite existing valid session at {auth_path}. "
            "Pass --force to replace it (a timestamped backup will still be created first)."
        )

    payload = build_offline_auth_payload(name=name, email=email, user_id=user_id)
    content = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")

    if dry_run:
        return {
            "action": "dry_run",
            "path": str(auth_path),
            "previous_status": info["status"],
            "would_backup": bool(info["exists"]),
            "would_lock": bool(lock),
            "payload": payload,
        }

    ensure_arc_not_running("init-offline-auth", allow_running=allow_running, error_cls=RescueError)

    backup_file: Optional[Path] = None
    if auth_path.exists():
        bdir = _make_unique_backup_dir(backup_root, "pre-init-auth")
        backup_file = bdir / "StorableAuthState.json"
        shutil.copy2(auth_path, backup_file)

    _safe_write_bytes(auth_path, content, mode=0o600)

    lock_res: Optional[Dict[str, Any]] = None
    if lock:
        from patcher.arc_patch import lock_auth_state

        lock_res = lock_auth_state(
            support_dir=support_dir,
            backup_root=backup_root,
            unlock=False,
            allow_running=allow_running,
        )

    return {
        "action": "initialized",
        "path": str(auth_path),
        "previous_status": info["status"],
        "backup_path": str(backup_file) if backup_file else None,
        "locked": bool(lock),
        "guard_backup": lock_res["backup"] if lock_res else None,
        "payload": payload,
    }


def init_auth_if_needed(
    support_dir: Path = DEFAULT_ARC_SUPPORT,
    backup_root: Path = DEFAULT_BACKUP_ROOT,
    lock: bool = False,
    dry_run: bool = False,
    allow_running: bool = False,
) -> Optional[Dict[str, Any]]:
    """Initialize offline auth only when StorableAuthState.json is missing/empty/signed-out."""
    support_dir = Path(support_dir).expanduser()
    info = inspect_auth_state(support_dir / "StorableAuthState.json")
    if info["has_valid_session"]:
        return None
    return init_offline_auth(
        support_dir=support_dir,
        backup_root=backup_root,
        lock=lock,
        force=False,
        dry_run=dry_run,
        allow_running=allow_running,
    )


# -------------------- Sidebar Snapshot Discovery & Recovery --------------------


@dataclasses.dataclass
class SidebarCandidate:
    path: Path
    display_name: str
    source: str  # "current" | "arc-snapshot" | "backup"
    mtime: float
    mtime_iso: str
    size_bytes: int
    valid_json: bool
    valid_sidebar: bool
    is_empty: bool
    is_intact: bool
    spaces: int
    pinned_tabs: int
    unpinned_tabs: int
    top_apps: int
    folders: int
    error: Optional[str] = None
    rank: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rank": self.rank,
            "path": str(self.path),
            "display_name": self.display_name,
            "source": self.source,
            "mtime": self.mtime,
            "mtime_iso": self.mtime_iso,
            "size_bytes": self.size_bytes,
            "size_human": _format_size(self.size_bytes),
            "valid_json": self.valid_json,
            "valid_sidebar": self.valid_sidebar,
            "is_empty": self.is_empty,
            "is_intact": self.is_intact,
            "spaces": self.spaces,
            "pinned_tabs": self.pinned_tabs,
            "unpinned_tabs": self.unpinned_tabs,
            "top_apps": self.top_apps,
            "folders": self.folders,
            "error": self.error,
        }


def inspect_sidebar_file(
    path: Path,
    source: str = "external",
    display_name: Optional[str] = None,
) -> SidebarCandidate:
    """Validate and summarize a StorableSidebar*.json file using sidebar_parser."""
    label = display_name or path.name
    try:
        st = path.stat()
        mtime = st.st_mtime
        size_bytes = st.st_size
    except OSError as exc:
        return SidebarCandidate(
            path=path,
            display_name=label,
            source=source,
            mtime=0.0,
            mtime_iso="unknown",
            size_bytes=0,
            valid_json=False,
            valid_sidebar=False,
            is_empty=True,
            is_intact=False,
            spaces=0,
            pinned_tabs=0,
            unpinned_tabs=0,
            top_apps=0,
            folders=0,
            error=f"stat failed: {exc}",
        )

    mtime_iso = _dt.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S")
    if size_bytes == 0:
        return SidebarCandidate(
            path=path,
            display_name=label,
            source=source,
            mtime=mtime,
            mtime_iso=mtime_iso,
            size_bytes=0,
            valid_json=False,
            valid_sidebar=False,
            is_empty=True,
            is_intact=False,
            spaces=0,
            pinned_tabs=0,
            unpinned_tabs=0,
            top_apps=0,
            folders=0,
            error="empty file",
        )

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return SidebarCandidate(
            path=path,
            display_name=label,
            source=source,
            mtime=mtime,
            mtime_iso=mtime_iso,
            size_bytes=size_bytes,
            valid_json=False,
            valid_sidebar=False,
            is_empty=True,
            is_intact=False,
            spaces=0,
            pinned_tabs=0,
            unpinned_tabs=0,
            top_apps=0,
            folders=0,
            error=f"invalid JSON: {exc}",
        )

    if not isinstance(raw, dict):
        return SidebarCandidate(
            path=path,
            display_name=label,
            source=source,
            mtime=mtime,
            mtime_iso=mtime_iso,
            size_bytes=size_bytes,
            valid_json=True,
            valid_sidebar=False,
            is_empty=True,
            is_intact=False,
            spaces=0,
            pinned_tabs=0,
            unpinned_tabs=0,
            top_apps=0,
            folders=0,
            error="JSON root is not an object",
        )

    try:
        parsed = parse_sidebar(raw)
    except (ValueError, TypeError, KeyError) as exc:
        return SidebarCandidate(
            path=path,
            display_name=label,
            source=source,
            mtime=mtime,
            mtime_iso=mtime_iso,
            size_bytes=size_bytes,
            valid_json=True,
            valid_sidebar=False,
            is_empty=True,
            is_intact=False,
            spaces=0,
            pinned_tabs=0,
            unpinned_tabs=0,
            top_apps=0,
            folders=0,
            error=str(exc),
        )

    stats = parsed.get("stats") or {}
    spaces = int(stats.get("spaces", 0))
    pinned_tabs = int(stats.get("pinnedTabs", 0))
    unpinned_tabs = int(stats.get("unpinnedTabs", 0))
    top_apps = int(stats.get("topApps", 0))
    folders = int(stats.get("folders", 0))
    is_empty = spaces == 0 and pinned_tabs == 0 and top_apps == 0 and unpinned_tabs == 0

    return SidebarCandidate(
        path=path,
        display_name=label,
        source=source,
        mtime=mtime,
        mtime_iso=mtime_iso,
        size_bytes=size_bytes,
        valid_json=True,
        valid_sidebar=True,
        is_empty=is_empty,
        is_intact=not is_empty,
        spaces=spaces,
        pinned_tabs=pinned_tabs,
        unpinned_tabs=unpinned_tabs,
        top_apps=top_apps,
        folders=folders,
        error=None,
    )


def _snapshot_name_sort_key(display_name: str) -> str:
    m = SNAPSHOT_TIMESTAMP_RE.match(Path(display_name).name)
    return m.group(1) if m else display_name


def discover_sidebar_snapshots(
    support_dir: Path = DEFAULT_ARC_SUPPORT,
    backup_root: Path = DEFAULT_BACKUP_ROOT,
) -> Tuple[Optional[SidebarCandidate], List[SidebarCandidate]]:
    """Scan support_dir for StorableSidebar.*.json and backup_root for **/StorableSidebar.json."""
    support_dir = Path(support_dir).expanduser()
    backup_root = Path(backup_root).expanduser()

    current_path = support_dir / "StorableSidebar.json"
    current: Optional[SidebarCandidate] = None
    if current_path.exists() and current_path.is_file():
        current = inspect_sidebar_file(current_path, source="current", display_name="StorableSidebar.json")

    seen: set[Path] = set()
    if current_path.exists():
        try:
            seen.add(current_path.resolve())
        except OSError:
            pass

    discovered: List[SidebarCandidate] = []

    if support_dir.exists() and support_dir.is_dir():
        for cand_path in sorted(support_dir.glob("StorableSidebar.*.json")):
            if not cand_path.is_file() or cand_path.name.endswith(".tmp"):
                continue
            resolved = cand_path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            discovered.append(
                inspect_sidebar_file(cand_path, source="arc-snapshot", display_name=cand_path.name)
            )

    if backup_root.exists() and backup_root.is_dir():
        for cand_path in sorted(backup_root.rglob("StorableSidebar.json")):
            if not cand_path.is_file():
                continue
            resolved = cand_path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            try:
                rel = str(cand_path.relative_to(backup_root))
            except ValueError:
                rel = str(cand_path)
            discovered.append(
                inspect_sidebar_file(cand_path, source="backup", display_name=f"backups/{rel}")
            )

    discovered.sort(
        key=lambda c: (
            1 if c.is_intact else 0,
            1 if c.valid_sidebar else 0,
            1 if c.valid_json else 0,
            c.mtime,
            _snapshot_name_sort_key(c.display_name),
            c.pinned_tabs + c.top_apps,
            c.spaces,
            c.folders,
            c.size_bytes,
        ),
        reverse=True,
    )

    for idx, cand in enumerate(discovered, start=1):
        cand.rank = idx

    return current, discovered


def restore_sidebar_snapshot(
    target: str,
    support_dir: Path = DEFAULT_ARC_SUPPORT,
    backup_root: Path = DEFAULT_BACKUP_ROOT,
    force: bool = False,
    dry_run: bool = False,
    allow_running: bool = False,
) -> Dict[str, Any]:
    """Safely restore a sidebar snapshot over <support_dir>/StorableSidebar.json."""
    support_dir = Path(support_dir).expanduser()
    backup_root = Path(backup_root).expanduser()
    dest = support_dir / "StorableSidebar.json"

    _current, candidates = discover_sidebar_snapshots(support_dir=support_dir, backup_root=backup_root)

    chosen: Optional[SidebarCandidate] = None
    if target.strip().lower() == "latest":
        for cand in candidates:
            if cand.is_intact:
                chosen = cand
                break
        if chosen is None:
            raise RescueError(
                f"No intact recoverable sidebar snapshot found in {support_dir} or {backup_root}."
            )
    else:
        direct_path = Path(target).expanduser()
        if direct_path.exists() and direct_path.is_file():
            chosen = inspect_sidebar_file(direct_path, source="explicit", display_name=direct_path.name)
        else:
            for cand in candidates:
                if target in (cand.display_name, cand.path.name, str(cand.path)):
                    chosen = cand
                    break
        if chosen is None:
            raise RescueError(f"Sidebar snapshot not found: {target}")

    if dest.exists() and chosen.path.resolve() == dest.resolve():
        raise RescueError(f"Refusing to restore active {dest} onto itself.")

    if not chosen.is_intact and not force:
        reason = chosen.error or "snapshot has 0 spaces and 0 tabs (empty sidebar)"
        raise RescueError(
            f"Refusing to restore corrupted or empty snapshot {chosen.path} ({reason}). "
            "Pass --force to override."
        )

    if dry_run:
        return {
            "action": "dry_run",
            "source": str(chosen.path),
            "dest": str(dest),
            "would_backup_current": dest.exists(),
            "forced": bool(force and not chosen.is_intact),
            "candidate": chosen.to_dict(),
        }

    ensure_arc_not_running("recover-sidebar --restore", allow_running=allow_running, error_cls=RescueError)

    backup_file: Optional[Path] = None
    if dest.exists():
        bdir = _make_unique_backup_dir(backup_root, "pre-restore")
        backup_file = bdir / "StorableSidebar.json"
        shutil.copy2(dest, backup_file)

    _safe_write_bytes(dest, chosen.path.read_bytes())

    return {
        "action": "restored",
        "source": str(chosen.path),
        "dest": str(dest),
        "backup_path": str(backup_file) if backup_file else None,
        "forced": bool(force and not chosen.is_intact),
        "candidate": chosen.to_dict(),
    }


def _valid_status_label(cand: SidebarCandidate) -> str:
    if not cand.valid_json:
        return "no (corrupt)"
    if not cand.valid_sidebar:
        return "no (schema)"
    if cand.is_empty:
        return "yes (empty)"
    return "yes"


def format_sidebar_recovery_table(
    current: Optional[SidebarCandidate],
    candidates: Sequence[SidebarCandidate],
    support_dir: Path,
    backup_root: Path,
) -> str:
    """Format current sidebar status and ranked recoverable snapshots as a readable table."""
    lines: List[str] = []
    active_path = support_dir / "StorableSidebar.json"
    lines.append(f"Active sidebar: {active_path}")
    if current is None:
        lines.append("  Status: MISSING")
    else:
        lines.append(
            f"  Status: valid={_valid_status_label(current)} | modified={current.mtime_iso} | "
            f"size={_format_size(current.size_bytes)} | spaces={current.spaces} | "
            f"pinned={current.pinned_tabs} | folders={current.folders}"
        )
        if current.error:
            lines.append(f"  Error:  {current.error}")

    lines.append("")
    lines.append(f"Recoverable snapshots ({len(candidates)} found in {support_dir} & {backup_root}):")
    if not candidates:
        lines.append("  (none found)")
        return "\n".join(lines)

    headers = ("#", "Source", "Filename", "Modified", "Size", "Valid JSON", "Spaces", "Pinned", "Folders")
    rows: List[Tuple[str, ...]] = []
    for c in candidates:
        rows.append(
            (
                str(c.rank or "-"),
                c.source,
                c.display_name,
                c.mtime_iso,
                _format_size(c.size_bytes),
                _valid_status_label(c),
                str(c.spaces) if c.valid_sidebar else "-",
                str(c.pinned_tabs) if c.valid_sidebar else "-",
                str(c.folders) if c.valid_sidebar else "-",
            )
        )

    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            if len(cell) > widths[i]:
                widths[i] = len(cell)

    right_align = {0, 4, 6, 7, 8}

    def fmt_row(cols: Sequence[str]) -> str:
        parts = []
        for i, cell in enumerate(cols):
            parts.append(cell.rjust(widths[i]) if i in right_align else cell.ljust(widths[i]))
        return "  " + " | ".join(parts)

    lines.append(fmt_row(headers))
    lines.append("  " + "-+-".join("-" * w for w in widths))
    for row in rows:
        lines.append(fmt_row(row))

    intact_count = sum(1 for c in candidates if c.is_intact)
    lines.append("")
    if intact_count > 0:
        lines.append(
            f"Intact snapshots: {intact_count}/{len(candidates)}. "
            "Restore newest intact snapshot with: arc-forever recover-sidebar --restore latest"
        )
    else:
        lines.append("Warning: No intact non-empty snapshots were found.")

    return "\n".join(lines)


# -------------------- CLI --------------------


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Arc Forever post-shutdown rescue utilities")
    sub = p.add_subparsers(dest="command", required=True)

    p_auth = sub.add_parser(
        "init-offline-auth",
        help="Synthesize local StorableAuthState.json when missing, empty, or signed out",
    )
    p_auth.add_argument(
        "--support-dir",
        default=str(DEFAULT_ARC_SUPPORT),
        help="Arc support dir (default ~/Library/Application Support/Arc)",
    )
    p_auth.add_argument(
        "--backup-dir",
        default=str(DEFAULT_BACKUP_ROOT),
        help="Backup directory for pre-overwrite backups & guard copy",
    )
    p_auth.add_argument("--name", default=DEFAULT_OFFLINE_NAME, help="Display name for local offline profile")
    p_auth.add_argument("--email", default=DEFAULT_OFFLINE_EMAIL, help="Email placeholder for local offline profile")
    p_auth.add_argument("--id", dest="user_id", default=None, help="Explicit offline user ID (default random)")
    p_auth.add_argument(
        "--lock",
        action="store_true",
        help="Update guard backup and lock StorableAuthState.json with chflags uchg",
    )
    p_auth.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing valid session (creates a timestamped backup first)",
    )
    p_auth.add_argument("--dry-run", action="store_true", help="Preview action without modifying files")
    p_auth.add_argument(
        "--allow-running",
        action="store_true",
        help="Allow writing even if Arc / Arc Offline is currently running",
    )
    p_auth.add_argument("--json", action="store_true", help="Emit JSON output")

    p_rec = sub.add_parser(
        "recover-sidebar",
        help="List and safely restore Arc dated sidebar snapshots and arc-forever backups",
    )
    p_rec.add_argument(
        "--list",
        action="store_true",
        help="List all recoverable snapshots and active sidebar status (default action)",
    )
    p_rec.add_argument(
        "--restore",
        metavar="LATEST_OR_PATH",
        default=None,
        help="Restore 'latest' intact snapshot or a specific snapshot path/filename",
    )
    p_rec.add_argument(
        "--support-dir",
        default=str(DEFAULT_ARC_SUPPORT),
        help="Arc support dir (default ~/Library/Application Support/Arc)",
    )
    p_rec.add_argument(
        "--backup-dir",
        default=str(DEFAULT_BACKUP_ROOT),
        help="Backup directory to scan and store pre-restore backups",
    )
    p_rec.add_argument(
        "--force",
        action="store_true",
        help="Allow restoring a corrupted or empty snapshot",
    )
    p_rec.add_argument("--dry-run", action="store_true", help="Preview restore without modifying files")
    p_rec.add_argument(
        "--allow-running",
        action="store_true",
        help="Allow restoring even if Arc / Arc Offline is currently running",
    )
    p_rec.add_argument("--json", action="store_true", help="Emit JSON output")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        if args.command == "init-offline-auth":
            res = init_offline_auth(
                support_dir=Path(args.support_dir),
                backup_root=Path(args.backup_dir),
                name=args.name,
                email=args.email,
                user_id=args.user_id,
                lock=args.lock,
                force=args.force,
                dry_run=args.dry_run,
                allow_running=args.allow_running,
            )
            if args.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
            else:
                if res["action"] == "dry_run":
                    print(f"[DRY RUN] Would initialize offline auth at: {res['path']}")
                    print(f"  Previous status: {res['previous_status']}")
                    print(f"  Would back up existing file: {res['would_backup']}")
                    print(f"  Would lock with chflags uchg: {res['would_lock']}")
                    print(json.dumps(res["payload"], indent=2, ensure_ascii=False))
                else:
                    print(f"Offline StorableAuthState.json created at: {res['path']}")
                    print(f"  Previous status: {res['previous_status']}")
                    if res["backup_path"]:
                        print(f"  Previous file backed up to: {res['backup_path']}")
                    if res["locked"]:
                        print(f"  Locked with chflags uchg (guard backup: {res['guard_backup']})")
                    else:
                        print("  Tip: Pass --lock (or run `arc-forever lock-auth`) to protect it with chflags uchg.")
            return 0

        if args.command == "recover-sidebar":
            support_dir = Path(args.support_dir).expanduser()
            backup_root = Path(args.backup_dir).expanduser()
            if args.restore:
                res = restore_sidebar_snapshot(
                    target=args.restore,
                    support_dir=support_dir,
                    backup_root=backup_root,
                    force=args.force,
                    dry_run=args.dry_run,
                    allow_running=args.allow_running,
                )
                if args.json:
                    print(json.dumps(res, indent=2, ensure_ascii=False))
                else:
                    cand = res["candidate"]
                    prefix = "[DRY RUN] " if res["action"] == "dry_run" else ""
                    print(f"{prefix}Restore source: {res['source']}")
                    print(f"{prefix}Destination:    {res['dest']}")
                    if res.get("backup_path"):
                        print(f"Pre-restore backup saved to: {res['backup_path']}")
                    elif res.get("would_backup_current"):
                        print("[DRY RUN] Would back up current StorableSidebar.json before restoring.")
                    print(
                        f"Snapshot stats: spaces={cand['spaces']} | pinned={cand['pinned_tabs']} | "
                        f"folders={cand['folders']} | size={cand['size_human']}"
                    )
                return 0

            current, candidates = discover_sidebar_snapshots(
                support_dir=support_dir,
                backup_root=backup_root,
            )
            if args.json:
                print(
                    json.dumps(
                        {
                            "support_dir": str(support_dir),
                            "backup_dir": str(backup_root),
                            "current": current.to_dict() if current else None,
                            "candidates": [c.to_dict() for c in candidates],
                        },
                        indent=2,
                        ensure_ascii=False,
                    )
                )
            else:
                print(format_sidebar_recovery_table(current, candidates, support_dir, backup_root))
            return 0
    except RescueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as exc:
        print(f"ERROR: command failed ({exc.returncode}): {exc.cmd}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
