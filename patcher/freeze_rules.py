#!/usr/bin/env python3
"""Non-invasive Arc freeze toolkit and cross-platform firewall/routing rule generator.

Provides:
- `backup`: cold backup of Storable*.json and company.thebrowser.Browser.plist
- `freeze-defaults`: disables Sparkle auto-updates & Firebase sync via macOS defaults,
  clears Sparkle cache, and locks LaunchDarkly cache plist (supports --dry-run)
- `rules`: generates ready-to-use block/reject rule files for:
  LuLu (macOS), Little Snitch (macOS), Clash/Mihomo (YAML), /etc/hosts,
  and Windows Defender Firewall (PowerShell).
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from patcher.process_guard import ensure_arc_not_running


class FreezeError(RuntimeError):
    """Raised when a freeze operation cannot safely proceed."""

ARC_DOMAINS: Sequence[str] = (
    "releases.arc.net.s3.us-east-2.amazonaws.com",
    "releases.arc.net",
    "content.arc.net",
    "app.launchdarkly.com",
    "clientstream.launchdarkly.com",
    "mobile.launchdarkly.com",
    "identitytoolkit.googleapis.com",
    "securetoken.googleapis.com",
    "firestore.googleapis.com",
    "thebrowsercompany.sentry.io",
    "bcny-arc-server-default-rtdb.firebaseio.com",
)

ARC_BUNDLE_ID = "company.thebrowser.Browser"
DEFAULT_ARC_SUPPORT = Path.home() / "Library" / "Application Support" / "Arc"
DEFAULT_PREFS_DIR = Path.home() / "Library" / "Preferences"
DEFAULT_SPARKLE_CACHE = Path.home() / "Library" / "Caches" / ARC_BUNDLE_ID / "org.sparkle-project.Sparkle"
DEFAULT_BACKUP_ROOT = Path.home() / ".config" / "arc-forever" / "backups"

STATE_FILES = (
    "StorableSidebar.json",
    "StorableWindows.json",
    "StorableArchive.json",
    "StorableAuthState.json",
)


def cold_backup(
    support_dir: Path = DEFAULT_ARC_SUPPORT,
    prefs_dir: Path = DEFAULT_PREFS_DIR,
    output_dir: Optional[Path] = None,
) -> Path:
    """Create a read-only cold backup of Arc state files and preference plists."""
    ts = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = output_dir or (DEFAULT_BACKUP_ROOT / f"cold-backup-{ts}")
    dest.mkdir(parents=True, exist_ok=True)

    manifest: Dict[str, List[str]] = {"state_files": [], "preferences": []}
    for name in STATE_FILES:
        src = support_dir / name
        if src.exists():
            shutil.copy2(src, dest / name)
            manifest["state_files"].append(name)

    if prefs_dir.exists():
        for plist in sorted(prefs_dir.glob("company.thebrowser.Browser*.plist")):
            shutil.copy2(plist, dest / plist.name)
            manifest["preferences"].append(plist.name)
        ld_plist = prefs_dir / "com.launchdarkly.client.plist"
        if ld_plist.exists():
            shutil.copy2(ld_plist, dest / ld_plist.name)
            manifest["preferences"].append(ld_plist.name)

    (dest / "manifest.json").write_text(
        json.dumps({"created_at": ts, "files": manifest}, indent=2) + "\n",
        encoding="utf-8",
    )
    return dest


def freeze_defaults(dry_run: bool = False, allow_running: bool = False) -> List[str]:
    """Disable Sparkle auto-updates & cloud sync in macOS defaults and lock LaunchDarkly cache."""
    if not dry_run:
        ensure_arc_not_running("freeze-defaults", allow_running=allow_running, error_cls=FreezeError)
    actions: List[str] = []
    cmds = [
        ["defaults", "write", ARC_BUNDLE_ID, "SUEnableAutomaticChecks", "-bool", "false"],
        ["defaults", "write", ARC_BUNDLE_ID, "SUAutomaticallyUpdate", "-bool", "false"],
        ["defaults", "write", ARC_BUNDLE_ID, "SUFeedURL", "-string", "https://releases.arc.invalid/updates.xml"],
        ["defaults", "write", ARC_BUNDLE_ID, "isFirebaseSyncEnabled", "-bool", "false"],
    ]
    for cmd in cmds:
        actions.append(" ".join(cmd))
        if not dry_run:
            subprocess.run(cmd, check=True)

    if DEFAULT_SPARKLE_CACHE.exists():
        actions.append(f"rm -rf {DEFAULT_SPARKLE_CACHE}")
        if not dry_run:
            shutil.rmtree(DEFAULT_SPARKLE_CACHE)

    ld_candidates = [
        DEFAULT_PREFS_DIR / "com.launchdarkly.client.plist",
        DEFAULT_ARC_SUPPORT / "LaunchDarkly",
    ]
    for cand in ld_candidates:
        if cand.exists():
            actions.append(f"chflags uchg {cand}")
            if not dry_run:
                subprocess.run(["chflags", "uchg", str(cand)], check=True)

    return actions


def render_lulu_rules(domains: Sequence[str] = ARC_DOMAINS) -> str:
    """Render LuLu (macOS firewall) JSON rule set for Arc Browser."""
    rules = []
    for d in domains:
        rules.append(
            {
                "key": f"{ARC_BUNDLE_ID}:{d}",
                "action": 0,  # 0 = block
                "endpointAddr": d,
                "endpointPort": "*",
                "name": "Arc",
                "path": "/Applications/Arc.app/Contents/MacOS/Arc",
                "scope": 0,
                "type": 3,
            }
        )
    return json.dumps({"Arc": rules}, indent=2) + "\n"


def render_little_snitch_rules(domains: Sequence[str] = ARC_DOMAINS) -> str:
    """Render Little Snitch (.lsrules) JSON rule group."""
    payload = {
        "name": "Arc Forever - Block Arc Backend",
        "description": "Blocks Arc auto-update, LaunchDarkly kill-switches, Firebase auth/sync, and Sentry.",
        "rules": [
            {
                "action": "deny",
                "process": "/Applications/Arc.app/Contents/MacOS/Arc",
                "remote-domains": list(domains),
                "notes": "Generated by arc-forever",
            }
        ],
    }
    return json.dumps(payload, indent=2) + "\n"


def render_clash_mihomo_rules(domains: Sequence[str] = ARC_DOMAINS) -> str:
    """Render Clash / Mihomo classical rule-provider YAML (use with REJECT policy)."""
    lines = [
        "# Arc Forever - Clash / Mihomo rule-set",
        "# Bind this rule-provider to REJECT in your Clash/Mihomo config.",
        "payload:",
    ]
    for d in domains:
        lines.append(f"  - DOMAIN,{d}")
    return "\n".join(lines) + "\n"


def render_hosts_block(domains: Sequence[str] = ARC_DOMAINS) -> str:
    """Render /etc/hosts entries (warning: system-wide, may affect other Firebase apps if added globally)."""
    lines = [
        "# >>> arc-forever BEGIN >>>",
        "# Note: identitytoolkit/securetoken/firestore.googleapis.com are shared Google Firebase hosts.",
        "# Prefer per-app firewall rules (LuLu / Little Snitch / Windows Firewall) if other apps use Firebase.",
    ]
    for d in domains:
        lines.append(f"0.0.0.0 {d}")
        lines.append(f":: {d}")
    lines.append("# <<< arc-forever END <<<")
    return "\n".join(lines) + "\n"


def render_windows_firewall_ps1(domains: Sequence[str] = ARC_DOMAINS) -> str:
    """Render PowerShell script creating outbound Windows Defender Firewall rules for Arc.exe."""
    domain_array = ",\n    ".join(f'"{d}"' for d in domains)
    return f'''#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Blocks Arc Browser backend domains via Windows Defender Firewall (outbound rules for Arc.exe).
.NOTES
    Generated by arc-forever. Run in an elevated PowerShell session.
#>
param(
    [string]$ArcExe = "$env:LOCALAPPDATA\\Microsoft\\WindowsApps\\Arc.exe",
    [switch]$Remove
)

$RulePrefix = "ArcForever-Block-"
$Domains = @(
    {domain_array}
)

if ($Remove) {{
    Get-NetFirewallRule -DisplayName "$RulePrefix*" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Write-Host "Removed existing $RulePrefix rules."
    exit 0
}}

if (-not (Test-Path $ArcExe)) {{
    Write-Warning "Arc.exe not found at $ArcExe. Pass -ArcExe <path> to scope rules strictly to Arc.exe."
}}

foreach ($domain in $Domains) {{
    try {{
        $ips = [System.Net.Dns]::GetHostAddresses($domain) | ForEach-Object {{ $_.IPAddressToString }} | Sort-Object -Unique
    }} catch {{
        Write-Warning "DNS lookup failed for $domain; skipping."
        continue
    }}
    if (-not $ips) {{ continue }}
    $ruleName = "$RulePrefix$domain"
    Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    $params = @{{
        DisplayName   = $ruleName
        Direction     = "Outbound"
        Action        = "Block"
        RemoteAddress = $ips
        Profile       = "Any"
        Description   = "Generated by arc-forever to freeze Arc backend host $domain"
    }}
    if (Test-Path $ArcExe) {{
        $params["Program"] = $ArcExe
    }}
    New-NetFirewallRule @params | Out-Null
    Write-Host "Blocked $domain ($($ips.Count) IPs)"
}}
'''


def generate_all_rules(output_dir: Path) -> Dict[str, Path]:
    """Write all 5 platform firewall/routing rule files into output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "lulu": (output_dir / "lulu-arc-block.json", render_lulu_rules()),
        "little-snitch": (output_dir / "little-snitch-arc-block.lsrules", render_little_snitch_rules()),
        "clash-mihomo": (output_dir / "clash-mihomo-arc-reject.yaml", render_clash_mihomo_rules()),
        "hosts": (output_dir / "hosts-arc-block.txt", render_hosts_block()),
        "windows-firewall": (output_dir / "windows-firewall-arc-block.ps1", render_windows_firewall_ps1()),
    }
    written: Dict[str, Path] = {}
    for key, (path, content) in files.items():
        path.write_text(content, encoding="utf-8")
        written[key] = path
    return written


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Non-invasive Arc freeze & firewall rules toolkit")
    sub = p.add_subparsers(dest="command", required=True)

    p_bk = sub.add_parser("backup", help="Cold backup of Arc Storable*.json and preferences")
    p_bk.add_argument("--support-dir", default=str(DEFAULT_ARC_SUPPORT))
    p_bk.add_argument("--prefs-dir", default=str(DEFAULT_PREFS_DIR))
    p_bk.add_argument("--output", help="Explicit destination directory")

    p_fr = sub.add_parser("freeze-defaults", help="Disable Sparkle/Firebase sync via macOS defaults")
    p_fr.add_argument("--dry-run", action="store_true", help="Print actions without executing")
    p_fr.add_argument(
        "--allow-running",
        action="store_true",
        help="Allow modifying defaults/caches even if Arc / Arc Offline is currently running",
    )

    p_rl = sub.add_parser("rules", help="Generate firewall & routing rules for all platforms")
    p_rl.add_argument("--output", default="generated-rules", help="Output directory for generated rule files")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    if args.command == "backup":
        dest = cold_backup(
            support_dir=Path(args.support_dir),
            prefs_dir=Path(args.prefs_dir),
            output_dir=Path(args.output) if args.output else None,
        )
        print(f"Cold backup created at: {dest}")
        return 0
    if args.command == "freeze-defaults":
        try:
            actions = freeze_defaults(dry_run=args.dry_run, allow_running=args.allow_running)
        except FreezeError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        prefix = "[DRY RUN] " if args.dry_run else ""
        for a in actions:
            print(f"{prefix}{a}")
        return 0
    if args.command == "rules":
        written = generate_all_rules(Path(args.output))
        for k, path in written.items():
            print(f"  {k:18s} -> {path}")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
