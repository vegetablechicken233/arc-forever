#!/usr/bin/env python3
"""Guard utilities to detect running Arc / Arc Offline processes before mutating local state."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import List, Optional, Type


class ArcRunningError(RuntimeError):
    """Raised when an operation refuses to proceed while Arc is running."""


def find_running_arc_pids() -> List[int]:
    """Return sorted PIDs of running `Arc` processes (covers both Arc.app and Arc-Offline.app).

    Degrades gracefully (returns empty list) if `pgrep` is unavailable on the platform.
    """
    pgrep_bin = shutil.which("pgrep")
    if not pgrep_bin:
        return []
    try:
        res = subprocess.run(
            [pgrep_bin, "-x", "Arc"],
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError:
        return []
    if res.returncode != 0:
        return []
    pids: List[int] = []
    for line in res.stdout.splitlines():
        token = line.strip()
        if token.isdigit():
            pids.append(int(token))
    return sorted(set(pids))


def find_running_app_pids(app_path: Path) -> List[int]:
    """Return sorted PIDs of running Arc processes launched from the specific `app_path` bundle."""
    pids = find_running_arc_pids()
    if not pids:
        return []
    ps_bin = shutil.which("ps")
    if not ps_bin:
        return []

    expanded = Path(app_path).expanduser()
    candidates = {
        str(expanded / "Contents" / "MacOS" / "Arc"),
        str(expanded.resolve() / "Contents" / "MacOS" / "Arc"),
    }

    try:
        res = subprocess.run(
            [ps_bin, "-o", "pid=,args=", "-p", ",".join(str(p) for p in pids)],
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError:
        return []
    if res.returncode != 0:
        return []

    matched: List[int] = []
    for line in res.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        cmdline = parts[1].strip()
        if any(cmdline == target or cmdline.startswith(target + " ") for target in candidates):
            matched.append(pid)
    return sorted(set(matched))


def ensure_arc_not_running(
    operation: str,
    *,
    allow_running: bool = False,
    app_path: Optional[Path] = None,
    error_cls: Type[Exception] = ArcRunningError,
) -> None:
    """Abort with a clear message if Arc (or a specific bundle) is running, unless allowed."""
    if allow_running:
        return
    pids = find_running_app_pids(app_path) if app_path is not None else find_running_arc_pids()
    if not pids:
        return
    pid_list = ", ".join(str(p) for p in pids)
    if app_path is not None:
        raise error_cls(
            f"Refusing to run '{operation}' while target app is running: {app_path} (PIDs: {pid_list}). "
            "Quit the app first (Cmd+Q), or pass --allow-running to override."
        )
    raise error_cls(
        f"Refusing to run '{operation}' while Arc / Arc Offline is running (PIDs: {pid_list}): "
        "exiting Arc may overwrite disk files with stale in-memory state. "
        "Quit Arc first (Cmd+Q), or pass --allow-running to override."
    )
