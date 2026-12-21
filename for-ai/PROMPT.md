# Ready-to-Copy Prompts for AI Agents（给 AI 直接复制用的提示词）

不会命令行也没关系。打开 **Claude Code、Codex、Cursor、Antigravity 或 OpenCode**，进入本仓库目录（或贴上本仓库链接），把下面对应场景的提示词直接复制发给 AI 即可。

---

## Prompt 1：一键把本机 Arc 做成离线版（不丢数据、不动原版）

### 中文版

```text
请先阅读当前仓库里的 for-ai/SKILL.md 并严格遵守里面的安全规范。
帮我把这台 Mac 上的 Arc Browser 做成彻底离线版（/Applications/Arc-Offline.app）：
1. 不要修改我原来的 /Applications/Arc.app；
2. 先运行只读 inspect 检查，再运行 backup 冷备份我的侧边栏和登录态；
3. 如果检测到 Arc 正在运行，先提醒我关闭，不要直接强杀进程；
4. 构建 /Applications/Arc-Offline.app 并执行 lock-auth 锁住登录态；
5. 完成后告诉我备份路径、修改摘要，以及怎么验证启动。
```

### English

```text
Please read `for-ai/SKILL.md` in this repository first and strictly follow all safety guardrails.
Help me build a completely offline copy of Arc Browser (`/Applications/Arc-Offline.app`) on this Mac:
1. Never modify my original `/Applications/Arc.app`.
2. Run read-only `inspect` first, then run `backup` to cold-backup my sidebar and auth state.
3. If Arc is currently running, ask me to quit it instead of killing the process.
4. Build `/Applications/Arc-Offline.app` and lock my auth state with `lock-auth`.
5. Summarize the backup path, patch report, and how I should verify the offline app.
```

---

## Prompt 2：已经被官方踢下线 / 卸载重装 / 侧边栏清空，急救恢复

### 中文版

```text
请先阅读当前仓库里的 for-ai/SKILL.md，按 Case B（停服后急救）的流程帮我恢复 Arc：
1. 先执行 backup 保留现状，如果 Arc 正在运行先提醒我关闭；
2. 用 recover-sidebar --list 扫描我电脑里残留的 Arc 自动日期快照和备份，把结果表格展示给我；
3. 如果当前 StorableSidebar.json 已被清空或损坏，先用 --dry-run 预览最新完整快照，经我确认后再恢复；
4. 用 init-offline-auth --dry-run 检查登录态，如果已登出或缺失，再帮我生成本地离线登录态并加锁（--lock）；
5. 如果本机是 Apple Silicon Mac 且装有 Arc.app，再帮我构建 /Applications/Arc-Offline.app；如果我只想要书签或不想打补丁，则导出 Netscape HTML 和 Markdown 书签文件给我。
```

### English

```text
Please read `for-ai/SKILL.md` in this repository and follow Case B (Post-Shutdown Rescue) to recover my Arc setup:
1. Run `backup` first to preserve current files, and ask me to quit Arc if it is running.
2. Run `recover-sidebar --list` to scan Arc's dated snapshots and backups, and show me the table.
3. If my active `StorableSidebar.json` is wiped or corrupted, preview `--restore latest --dry-run` first and restore only after I confirm.
4. Check `init-offline-auth --dry-run`; if my auth state is missing or signed out, synthesize and lock (`--lock`) an offline auth state.
5. If `/Applications/Arc.app` is installed on Apple Silicon, inspect and build `/Applications/Arc-Offline.app`; otherwise export my bookmarks to Netscape HTML and Markdown.
```

---

## Prompt 3：把 Arc 侧边栏接到我的私有 GitHub 仓库实现跨电脑同步

### 中文版

```text
请先阅读当前仓库里的 for-ai/SKILL.md，帮我配置基于「私有 GitHub 仓库」的 Arc 跨电脑同步：
1. 我已经建好了一个私有仓库（务必先帮我确认它是 Private，严禁推送到公开仓库）：git@github.com:<your-username>/arc-sync-private.git
2. 先执行 backup 备份本机状态，再运行 sync init 绑定这个私有仓库（只同步 4 个 Storable*.json，绝不同步 User Data）；
3. 帮我推送第一份状态到私有仓库，并确认提交里只有 Storable*.json；
4. 帮我生成定时后台推送的 macOS LaunchAgent（不自动加载，先给我看内容和加载命令）；
5. 告诉我另一台电脑怎么接入，以及如何在 GitHub Pages 网页版里用最小权限 Fine-grained PAT 查看和编辑我的侧边栏。
```

### English

```text
Please read `for-ai/SKILL.md` in this repository and help me configure cross-device Arc sync using my Private GitHub Repository:
1. My private repo URL is `git@github.com:<your-username>/arc-sync-private.git` (please remind/verify it is Private — never push Arc state to a public repo).
2. Run `backup` first, then run `sync init` for that repo (syncing ONLY the 4 `Storable*.json` files, never `User Data/`).
3. Push the initial state and verify only `Storable*.json` files are committed.
4. Generate a macOS LaunchAgent plist for periodic background pushes (show me the file and `launchctl` command before loading it).
5. Explain how to connect my second Mac and how to view/edit my sidebar in the GitHub Pages web portal using a repo-scoped Fine-grained PAT.
```
