---
name: arc-forever
description: >
  Make Arc Browser run completely offline without official servers, rescue signed-out or wiped
  sidebars after the Dec 22 shutdown, export bookmarks, or configure cross-device Private GitHub
  Repo sync using the local `arc-forever` CLI (zero third-party Python dependencies).
---

# Arc Forever — AI Agent Workflow

Use this skill when a user asks you to make their Arc Browser run offline, recover from a forced
sign-out or wiped sidebar after Dec 22, export Arc Spaces/bookmarks, generate firewall block rules,
or set up cross-device sync with a **private** GitHub repository.

All commands assume you are inside the `arc-forever` repository root and invoke `./bin/arc-forever`
(requires only Python 3 standard library).

## Non-Negotiable Safety Guardrails

1. **Backup and inspect first**: ALWAYS run `./bin/arc-forever backup` before changing any Arc state
   file, and ALWAYS run read-only `./bin/arc-forever inspect /Applications/Arc.app` before `patch`.
   `inspect` and `patch` are fail-closed — if any target is missing or ambiguous, stop immediately
   and report the error instead of forcing or guessing offsets.
2. **Never kill Arc without asking**: Check whether Arc is running (`pgrep -x Arc`), and if it is,
   ask the user to quit Arc (or confirm you may quit it) before patching, restoring a sidebar, or
   modifying `StorableAuthState.json`. Write-capable CLI commands (`recover-sidebar --restore`,
   `init-offline-auth`, `lock-auth`, `sync pull`, `freeze`, `launch`, and `patch` when modifying
   auth or overwriting a running destination app) also enforce a built-in running-process guard and
   refuse writes unless `--allow-running` is explicitly passed (`--list`, `--dry-run`, and periodic
   background `sync push` are never blocked).
3. **Never touch original `/Applications/Arc.app`**: `patch` must ALWAYS write to a separate app
   bundle (default `/Applications/Arc-Offline.app`). Never patch `/Applications/Arc.app` in-place.
4. **Private repository ONLY for sync**: `StorableAuthState.json` and `StorableSidebar.json` contain
   personal session data and bookmarks. NEVER commit or push them to a public GitHub repository,
   never paste their contents into public issues/PRs, and never sync Chromium's `User Data/`
   directory.
5. **Never ask users to expose secrets**: Fine-grained GitHub PATs belong only in the user's browser
   `localStorage` (for the GitHub Pages viewer) or local git credential helper / SSH key — never
   write tokens into tracked files or public chat logs.
6. **Confirm before destructive overrides**: Do not pass `--force` to `init-offline-auth` or
   `recover-sidebar` unless you have shown the user the `--dry-run` output and received explicit
   confirmation.

## Step 0: Detect the User's Environment (Read-Only)

Run read-only checks first to classify the user into Case A, B, or C:

```bash
uname -s -m
ls -d /Applications/Arc.app 2>/dev/null || echo "NO_ARC_APP"
pgrep -x Arc >/dev/null && echo "ARC_RUNNING" || echo "ARC_STOPPED"
./bin/arc-forever recover-sidebar --list
```

Also inspect whether `~/Library/Application Support/Arc/StorableAuthState.json` has a valid session
via `./bin/arc-forever init-offline-auth --dry-run` (note: exit code 2 with "Refusing to overwrite
existing valid session" means the user is still logged in — that is **Case A**; exit code 0 with
`previous_status` of `missing`, `empty`, or `signed_out` means **Case B**).

---

## Case A: Arc Is Installed & Still Logged In (macOS Apple Silicon)

Goal: Build `/Applications/Arc-Offline.app` cleanly without losing data or touching original `Arc.app`.

1. **Read-only Mach-O check (fail-closed)**:
   ```bash
   ./bin/arc-forever inspect /Applications/Arc.app
   ```
   Verify all code targets and backend hostnames resolve cleanly. If `inspect` exits non-zero, stop
   and fall back to Case C (non-invasive freeze + firewall rules).
2. **Cold backup**:
   ```bash
   ./bin/arc-forever backup
   ```
   Record the printed backup directory (`~/.config/arc-forever/backups/cold-backup-<timestamp>`).
3. **Ask the user to quit Arc** if `ARC_RUNNING` was detected, then **build offline app**:
   ```bash
   ./bin/arc-forever patch
   ```
   This copies `/Applications/Arc.app` to `/Applications/Arc-Offline.app`, patches `userStatus`,
   farewell/force-sign-out flags, `AppDelegate.signOut:`, replaces backend hostnames with `.invalid`,
   and ad-hoc signs the outer bundle.
4. **Lock local auth state** so accidental sign-out cannot wipe it:
   ```bash
   ./bin/arc-forever lock-auth
   ```
5. **Verify**: Ask the user to launch `/Applications/Arc-Offline.app` and confirm Spaces, pinned
   tabs, and folders appear normally with no sign-out prompt.
6. **Optional — Private GitHub Repo Sync**: Follow the Sync section below if the user wants
   cross-device sync or GitHub Pages viewing.

---

## Case B: Already Signed Out / Locked Out / Wiped After Dec 22

Goal: Recover the user's sidebar from Arc's dated snapshots or backups, synthesize a valid local
offline `StorableAuthState.json`, and build `Arc-Offline.app`.

1. **Cold backup of current state** (even if partially wiped, preserve everything first):
   ```bash
   ./bin/arc-forever backup
   ```
2. **Ask the user to quit Arc** if running.
3. **Inspect recoverable sidebar snapshots**:
   ```bash
   ./bin/arc-forever recover-sidebar --list
   ```
   Check the "Active sidebar" line and the ranked snapshot table.
   - If the active `StorableSidebar.json` is missing, corrupt, or empty (`spaces=0, pinned=0`),
     preview the best intact snapshot first:
     ```bash
     ./bin/arc-forever recover-sidebar --restore latest --dry-run
     ```
     Show the user the snapshot timestamp, Space count, and pinned tab count. Once confirmed, run:
     ```bash
     ./bin/arc-forever recover-sidebar --restore latest
     ```
     (Or pass an explicit snapshot filename/path chosen by the user.)
4. **Synthesize and lock offline auth state**:
   Preview first, then apply with `--lock`:
   ```bash
   ./bin/arc-forever init-offline-auth --dry-run
   ./bin/arc-forever init-offline-auth --name "Local User" --email "offline@arc.local" --lock
   ```
   (`init-offline-auth` refuses to overwrite a valid session unless `--force` is passed.)
5. **Build offline Arc** (on macOS Apple Silicon when `/Applications/Arc.app` exists):
   ```bash
   ./bin/arc-forever inspect /Applications/Arc.app
   ./bin/arc-forever patch
   ```
   (If the user prefers a single wrapper command to start Arc: `./bin/arc-forever launch --no-sync`.)
6. **Verify**: Ask the user to open `/Applications/Arc-Offline.app` and verify they land directly in
   their restored Spaces without hitting the login screen.

---

## Case C: Uninstalled Arc / Intel Mac / Windows / No Binary Patching

Goal: Rescue bookmarks into portable formats or freeze Arc non-invasively using OS firewall/proxy rules.

1. **Export bookmarks** (works directly on `~/Library/Application Support/Arc/StorableSidebar.json`
   or any snapshot file path):
   ```bash
   ./bin/arc-forever parse --stats-only
   ./bin/arc-forever export --format netscape -o arc-bookmarks.html
   ./bin/arc-forever export --format markdown -o arc-bookmarks.md
   ./bin/arc-forever export --format space-html --space "<Space Name>" -o space-share.html
   ```
   `arc-bookmarks.html` imports directly into Chrome, Safari, Firefox, Brave, and Zen Browser.
2. **Non-invasive macOS defaults freeze** (preview first, confirm with user before executing):
   ```bash
   ./bin/arc-forever freeze --dry-run
   ./bin/arc-forever freeze
   ```
3. **Generate 5-platform firewall / routing rules** (LuLu, Little Snitch, Clash/Mihomo, `/etc/hosts`,
   Windows Defender Firewall PowerShell):
   ```bash
   ./bin/arc-forever rules --output ./generated-rules
   ```
   Explain which generated file matches the user's platform. Warn that `/etc/hosts` blocks shared
   Firebase domains system-wide, so per-app rules (LuLu, Little Snitch, Windows Firewall) are
   preferred when available.

---

## Optional: Cross-Device Sync via Private GitHub Repo

Strictly syncs ONLY the 4 state files (`StorableSidebar.json`, `StorableWindows.json`,
`StorableArchive.json`, `StorableAuthState.json`) — never `User Data/`.

1. Confirm the target GitHub repository is **Private** (never public).
2. Initialize config (`~/.config/arc-forever/config.json`, mode `0600`):
   ```bash
   ./bin/arc-forever sync init --url git@github.com:<your-username>/arc-sync-private.git
   ```
3. Push initial state from the primary Mac (`sync push` validates `StorableSidebar.json` before
   pushing and refuses corrupted JSON or empty sidebars; pass `--force` only if intentionally
   pushing an empty sidebar):
   ```bash
   ./bin/arc-forever sync push -m "initial arc state"
   ```
4. On a second Mac (after `backup` and `patch`), run `sync init` with the same private repo URL and:
   ```bash
   ./bin/arc-forever sync pull
   ```
5. Daily launcher (pull + restore auth -> run `Arc-Offline.app` -> push on quit):
   ```bash
   ./bin/arc-forever launch
   ```
6. Optional periodic background backup (macOS LaunchAgent every 30 min; `sync init` and
   `sync launchagent` automatically create the log directory `~/.config/arc-forever/logs`):
   ```bash
   ./bin/arc-forever sync launchagent --output ~/Library/LaunchAgents/io.arc-forever.sync.plist
   ```
7. Optional Web Portal (`web/` hosted on GitHub Pages):
   User opens the static portal, switches to **GitHub 私有仓库**, enters `<owner>/<repo>` and a
   Fine-grained PAT scoped ONLY to `Contents: Read and write` on that single private repo. The PAT
   stays exclusively in browser `localStorage`. Sidebars larger than 1 MB automatically fall back
   from the GitHub Contents API to the Git Blobs API.

## Rollback & Recovery Reference

- Original `/Applications/Arc.app` is never modified; deleting `/Applications/Arc-Offline.app`
  completely removes the patched copy.
- All backups live under `~/.config/arc-forever/backups/`.
- To unlock `StorableAuthState.json` if needed: `./bin/arc-forever lock-auth --unlock`.
- On concurrent multi-device edits, `sync push` never force-pushes — it preserves local commits on
  `conflict/<hostname>-<timestamp>` and writes a local backup snapshot.
