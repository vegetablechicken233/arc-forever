# Arc Forever

**English** | [简体中文](README.zh-CN.md)

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](https://github.com/the-shop/mitnc/blob/main/LICENSE)
[![Web Portal](https://img.shields.io/badge/GitHub%20Pages-Web%20Portal-blue.svg)](https://vegetablechicken233.github.io/arc-forever/)

Keep **Arc Browser** working offline after The Browser Company's December 22, 2026 shutdown, recover your Spaces and offline session even if you were already locked out, and sync across devices with **zero servers** using your own **private GitHub repository + GitHub Pages**.

- **Zero third-party Python dependencies**: the entire CLI uses Python 3 standard library only.
- **Zero-server / zero-build web portal**: static SPA (`web/`) deploys straight to GitHub Pages; your Fine-grained PAT stays strictly in browser `localStorage`.
- **Non-destructive & zero vendor binaries**: always patches a separate `/Applications/Arc-Offline.app` copy and never modifies `/Applications/Arc.app`.

> [!IMPORTANT]
> **Recommended before shutdown: download & archive the final official pre-shutdown `Arc.app` package right now!**
>
> This repository only hosts open-source scripts and never redistributes the ~890 MB proprietary `Arc.app` binary. While the official CDN is still online, grab a cold copy of the final release (`1.178.2`, Chromium `159.0.8154.108`, ~451 MiB) so you can always rebuild an offline copy on a new or wiped Mac:
>
> ```bash
> curl -LO https://releases.arc.net/release/Arc-1.178.2-93916.zip
> ```
>
> To patch directly from an archived zip without overwriting your installed app: unzip it to a folder, run `./bin/arc-forever inspect /path/to/Arc.app`, then `./bin/arc-forever patch /path/to/Arc.app --output /Applications/Arc-Offline.app`. After the official CDN goes offline, you can still use any pre-shutdown `1.176`–`1.178` copy from Time Machine, your Downloads folder, or a checksum-verified community archive.

---

## Let Your AI Agent Do It (For AI Agents)

Prefer not to run commands manually? Open **Codex, Cursor, Antigravity, OpenCode**, or any coding agent inside this repo and paste:

```text
Please read for-ai/SKILL.md in this repository first and strictly follow all safety guardrails.
Help me build a fully offline copy of Arc Browser (/Applications/Arc-Offline.app) on this Mac:
1. Never modify my original /Applications/Arc.app;
2. Run read-only `inspect` first, then `backup` to cold-backup my sidebar and auth state;
3. If Arc is currently running, ask me to quit it first instead of force-killing it;
4. Build /Applications/Arc-Offline.app and run `lock-auth` to protect StorableAuthState.json;
5. Report the backup path, patch summary, and how to verify launch.
```

- **More ready-to-paste prompts (EN / ZH-CN)**: [for-ai/PROMPT.md](for-ai/PROMPT.md) (one-click offline build, post-shutdown rescue, private GitHub sync).
- **Install as an Agent Skill**: copy [for-ai/SKILL.md](for-ai/SKILL.md) into your agent's skill directory (e.g. `~/.agents/skills/arc-forever/SKILL.md` or `.cursor/rules/`).
- **LLM Index (`llms.txt`)**: [for-ai/llms.txt](for-ai/llms.txt) or live at `https://vegetablechicken233.github.io/arc-forever/llms.txt`.

---

## Architecture (Zero-Server Edition)

```mermaid
flowchart LR
  subgraph Local["Local Mac / Windows"]
    Arc["Arc-Offline.app / Frozen Arc"]
    State["4 Storable*.json files (never User Data)"]
    CLI["bin/arc-forever CLI"]
    Arc <--> State
    State <--> CLI
  end

  GH["Your Private GitHub Repo (git)"]
  Pages["GitHub Pages Static Portal (web/)"]

  CLI <-->|"git pull / push (conflict branch safe)"| GH
  Pages <-->|"GitHub REST API (PAT in localStorage only)"| GH
```

---

## 3-Minute Quick Start

### 1. Build Offline Arc (macOS Apple Silicon)

```bash
# 1) Read-only dynamic inspection of arm64 Mach-O targets (fail-closed)
./bin/arc-forever inspect /Applications/Arc.app

# 2) Cold-backup your sidebar, windows, archive, and auth state
./bin/arc-forever backup

# 3) Quit running Arc, then build /Applications/Arc-Offline.app (leaves Arc.app untouched)
./bin/arc-forever patch

# 4) Lock StorableAuthState.json against accidental sign-out (unlock with --unlock)
./bin/arc-forever lock-auth
```

The patcher dynamically locates all targets via Mach-O segments, `ADRP+ADD` cross-references, `LC_FUNCTION_STARTS`, and ObjC metadata (zero hardcoded version offsets; aborts cleanly on any mismatch):
- Forces `userStatus(client:)` to always return `.valid`
- Sets `arc-farewell-banner-enabled` and `arc-force-sign-out-enabled` defaults to `false`
- Disables menu bar `AppDelegate.signOut:`
- Replaces 10 vendor backend hostnames in-place with equal-length RFC 2606 `.invalid` domains
- Re-signs the standalone copy with clean non-restricted entitlements (keeping untouched embedded frameworks validly signed)

### 2. Post-Shutdown Rescue (Already Signed Out / Reinstalled / Wiped Sidebar)

```bash
# 1) Cold-backup current state first
./bin/arc-forever backup

# 2) Scan dated Arc snapshots (StorableSidebar.*.json) and local backups
./bin/arc-forever recover-sidebar --list

# 3) Preview and restore the latest intact snapshot
./bin/arc-forever recover-sidebar --restore latest --dry-run
./bin/arc-forever recover-sidebar --restore latest

# 4) Generate a local offline StorableAuthState.json + lock it
./bin/arc-forever init-offline-auth --dry-run
./bin/arc-forever init-offline-auth --name "Local User" --email "offline@arc.local" --lock

# 5) Build offline app and launch
./bin/arc-forever patch
./bin/arc-forever launch --no-sync
```

### 3. Already Uninstalled Arc, Intel Mac, Windows, or No Binary Patching

- **Uninstalled Arc on Apple Silicon Mac (want to restore Arc)**: macOS uninstalls leave `~/Library/Application Support/Arc/` intact. Download the final official pre-shutdown zip (`https://releases.arc.net/release/Arc-1.178.2-93916.zip`, while still available) or recover any `1.176`–`1.178` `Arc.app` from Time Machine / backups, then run Section 2 (`recover-sidebar` + `init-offline-auth` + `patch`).
- **No package available / Intel Mac / Windows / prefer no binary patching**: export your bookmarks losslessly or freeze your install with firewall rules:

```bash
# Parse and export bookmarks (Netscape HTML imports directly into Chrome / Safari / Firefox / Zen)
./bin/arc-forever parse --stats-only
./bin/arc-forever export --format netscape -o arc-bookmarks.html
./bin/arc-forever export --format markdown -o arc-bookmarks.md
./bin/arc-forever export --format space-html --space "Engineering" -o engineering.html

# Non-invasive macOS defaults freeze (preview first with --dry-run)
./bin/arc-forever freeze --dry-run

# Generate LuLu / Little Snitch / Clash-Mihomo / hosts / Windows Defender Firewall rules
./bin/arc-forever rules --output ./generated-rules
```

### 4. Cross-Device Sync (Private GitHub Repo) & GitHub Pages Portal

Only syncs the 4 lightweight JSON state files (`StorableSidebar.json`, `StorableWindows.json`, `StorableArchive.json`, `StorableAuthState.json`) — **never touches Chromium `User Data`**.

```bash
# 1) Create a PRIVATE GitHub repository first (must be Private!)
./bin/arc-forever sync init --url git@github.com:<your-username>/arc-sync-private.git

# 2) Manual push / pull (validates StorableSidebar.json before push; blocks pull while Arc is running)
./bin/arc-forever sync push
./bin/arc-forever sync pull

# 3) All-in-one launcher: pull + restore auth -> launch Arc-Offline.app -> push on quit
./bin/arc-forever launch

# 4) Optional: generate a macOS LaunchAgent for periodic 30-minute background push
./bin/arc-forever sync launchagent --output ~/Library/LaunchAgents/io.arc-forever.sync.plist
```

**Static Web Portal (`web/`)**: live at https://vegetablechicken233.github.io/arc-forever/ (or fork and enable GitHub Pages via Actions using `.github/workflows/deploy-pages.yml`):
1. **Demo mode**: explore with built-in anonymized sample Spaces.
2. **Local file**: drag and drop `StorableSidebar.json` to browse, search, edit, and export bookmarks 100% locally in your browser.
3. **Private GitHub repo**: connect `<your-username>/arc-sync-private` with a single-repo Fine-grained PAT (`Contents: Read and write`), stored only in your browser's `localStorage`, to view and edit your Spaces from mobile or any computer (automatically falls back to the Git Blobs API for `StorableSidebar.json` files larger than 1 MB).

---

## Repository Layout

| Path | Purpose |
|---|---|
| `bin/arc-forever` | Unified CLI entrypoint |
| `patcher/` | Dynamic arm64 Mach-O offline patcher (`arc_patch.py`) & backup/freeze/firewall rules (`freeze_rules.py`) |
| `sync/` | Post-shutdown rescue (`rescue.py`), sidebar parser/exporter (`sidebar_parser.py`), private GitHub sync (`arc_sync.py`) |
| `web/` | Zero-build static Web portal + `llms.txt` |
| `for-ai/` | AI Agent templates (`SKILL.md`, `PROMPT.md`, `llms.txt`) |
| `.github/workflows/deploy-pages.yml` | Automatic GitHub Pages deployment workflow |

---

## FAQ & Security

### Can I keep using Arc Browser after the December 22, 2026 shutdown?

Yes. On Apple Silicon Macs, `./bin/arc-forever patch` builds a standalone offline copy at `/Applications/Arc-Offline.app` (without touching `/Applications/Arc.app`). It dynamically removes forced sign-out, the farewell banner, menu-bar sign-out, and vendor backend calls while preserving your local Spaces, profiles, and extensions. On Intel Macs or Windows, you can freeze your install with generated firewall rules (`./bin/arc-forever rules`) or export your Spaces losslessly.

### What if Arc already signed me out or I uninstalled `Arc.app`?

Uninstalling Arc on macOS does not delete `~/Library/Application Support/Arc/`. Your sidebar (`StorableSidebar.json`) and dated snapshots (`StorableSidebar.*.json`) remain on disk. Run `./bin/arc-forever recover-sidebar --list` to find and restore the latest intact snapshot, run `./bin/arc-forever init-offline-auth --lock` to create a valid local offline session, and patch either the archived official `Arc-1.178.2-93916.zip` package or a `1.176`–`1.178` copy from Time Machine.

### How do I export Arc Spaces and pinned tabs from `StorableSidebar.json` to Chrome / Safari / Zen?

Either drag and drop `~/Library/Application Support/Arc/StorableSidebar.json` directly into the [online Web Portal](https://vegetablechicken233.github.io/arc-forever/) (100% local in your browser) and click **Export HTML Bookmarks**, or run:

```bash
./bin/arc-forever export --format netscape -o arc-bookmarks.html
```

The resulting Netscape HTML bookmark file preserves Space and folder hierarchy and imports directly into Chrome, Safari, Firefox, Brave, and Zen Browser. Markdown and single-Space HTML share exports are also supported.

### Is it safe? Does it send my data or GitHub token anywhere?

Arc Forever uses **zero backend servers** and **zero third-party Python dependencies**:
- Local CLI commands and browser-based `StorableSidebar.json` exports never touch the network.
- Cross-device sync talks directly to your own **Private** GitHub repository (syncing only the 4 `Storable*.json` state files, never Chromium `User Data`). Never sync to a public repository, since `StorableAuthState.json` and `StorableSidebar.json` contain your local session and personal bookmarks.
- In the GitHub Pages Web Portal, your single-repo Fine-grained PAT is stored strictly in browser `localStorage` and sent only to `api.github.com`.
- **How to revert completely**: delete `/Applications/Arc-Offline.app` (your original `/Applications/Arc.app` is never modified). Backups live in `~/.config/arc-forever/backups/`. Unlock auth with `./bin/arc-forever lock-auth --unlock`.
- **What if two Macs edit simultaneously**: `sync push` validates `StorableSidebar.json` integrity before committing (refusing corrupted or empty sidebars unless `--force` is passed for an empty sidebar) and never force-pushes over remote changes — it saves local commits to `conflict/<hostname>-<timestamp>` and keeps a local snapshot. Write commands (`recover-sidebar --restore`, `init-offline-auth`, `lock-auth`, `sync pull`, `freeze`, `launch`) also detect running Arc processes and require quitting Arc first (or passing `--allow-running`).

## License

[MIT + NO CLAUDE License (MITNC-1.0)](https://github.com/the-shop/mitnc) (`LicenseRef-MITNC-1.0`). See [LICENSE](LICENSE) for full terms.
