# Arc Forever

[English](README.md) | **简体中文**

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](https://github.com/the-shop/mitnc/blob/main/LICENSE)
[![Web Portal](https://img.shields.io/badge/GitHub%20Pages-在线空间门户-blue.svg)](https://vegetablechicken233.github.io/arc-forever/)

让 **Arc Browser** 彻底脱离官方服务器依赖，安全离线运行，停服后也能一键恢复侧边栏与离线登录态，并通过你自己的 **GitHub 私有仓库 + GitHub Pages 静态页** 实现零服务器跨设备同步。

- **零第三方 Python 依赖**：全部 CLI 工具仅用 Python 3 标准库。
- **零服务器 / 零构建前端**：静态 Web 门户（`web/`）直接托管在 GitHub Pages，Fine-grained PAT 只存在你本机浏览器 `localStorage`。
- **不动原版软件、零官方二进制**：离线补丁永远输出到独立副本 `/Applications/Arc-Offline.app`，不修改 `/Applications/Arc.app`。

> [!IMPORTANT]
> **强烈建议：趁官方下载源还在，立刻下载一份停服前的官方原版安装包留底！**
>
> 本仓库只托管开源脚本，不直接分发约 890 MB 的官方闭源 `Arc.app` 二进制。建议现在就下载官方最后一个停服前版本（`1.178.2`，Chromium `159.0.8154.108`，约 451 MiB）存进本地备份盘，日后换机或重装系统随时可重新打包离线版：
>
> ```bash
> curl -LO https://releases.arc.net/release/Arc-1.178.2-93916.zip
> ```
>
> 从存档包直接打包离线版（不覆盖现有应用）：解压后先执行 `./bin/arc-forever inspect /path/to/Arc.app`，再运行 `./bin/arc-forever patch /path/to/Arc.app --output /Applications/Arc-Offline.app`。若官方源后续下线，也可使用 Time Machine、本地旧下载目录或经校验的社区归档中的 `1.176`–`1.178` 原版包。

---

## 交给 AI 帮你一键搞定（For AI Agents）

不想自己敲命令？打开 **Codex、Cursor、Antigravity、OpenCode** 或任意编程 Agent，进入本仓库目录，把下面这段提示词直接发给 AI：

```text
请先阅读当前仓库里的 for-ai/SKILL.md 并严格遵守里面的安全规范。
帮我把这台 Mac 上的 Arc Browser 做成彻底离线版（/Applications/Arc-Offline.app）：
1. 不要修改我原来的 /Applications/Arc.app；
2. 先运行只读 inspect 检查，再运行 backup 冷备份我的侧边栏和登录态；
3. 如果检测到 Arc 正在运行，先提醒我关闭，不要直接强杀进程；
4. 构建 /Applications/Arc-Offline.app 并执行 lock-auth 锁住登录态；
5. 完成后告诉我备份路径、修改摘要，以及怎么验证启动。
```

- **更多现成提示词（中英双语）**：见 [for-ai/PROMPT.md](for-ai/PROMPT.md)（覆盖「一键离线」「停服后急救恢复」「接私有 GitHub 跨电脑同步」三大场景）。
- **安装为 Agent Skill**：直接将 [for-ai/SKILL.md](for-ai/SKILL.md) 复制到你的工具技能目录即可（例如 `~/.agents/skills/arc-forever/SKILL.md` 或 `.cursor/rules/`）。
- **给 LLM 读取的索引文件**：[for-ai/llms.txt](for-ai/llms.txt)（在线地址：`https://vegetablechicken233.github.io/arc-forever/llms.txt`）。

---

## 整体架构（零服务器、清爽主力版）

```mermaid
flowchart LR
  subgraph Local["本机 Mac / Windows"]
    Arc["Arc-Offline.app / 冻结版 Arc"]
    State["4 个 Storable*.json（绝不碰 User Data）"]
    CLI["bin/arc-forever CLI"]
    Arc <--> State
    State <--> CLI
  end

  GH["你的私有 GitHub 仓库 (git)"]
  Pages["GitHub Pages 静态门户 (web/)"]

  CLI <-->|"git pull / push（冲突自动开分支）"| GH
  Pages <-->|"GitHub REST API（PAT 仅存 localStorage）"| GH
```

---

## 3 分钟手动上手

### 1. 构建离线版 Arc（macOS Apple Silicon）

```bash
# 1) 只读检查当前 Arc.app，动态定位全部 arm64 Mach-O 目标（fail-closed）
./bin/arc-forever inspect /Applications/Arc.app

# 2) 冷备份当前侧边栏、窗口、归档与登录态
./bin/arc-forever backup

# 3) 先退出正在运行的 Arc，再复制构建 /Applications/Arc-Offline.app（不动原版 Arc.app）
./bin/arc-forever patch

# 4) 锁定 StorableAuthState.json（防误清登录态；需要解锁时加 --unlock）
./bin/arc-forever lock-auth
```

补丁通过 Mach-O 段表、`ADRP+ADD` 交叉引用、`LC_FUNCTION_STARTS` 与 ObjC 元数据动态定位目标（零硬编码偏移，任意目标缺失或歧义即中止写入）：将 `userStatus(client:)` 恒返回 `.valid`、关闭 `arc-farewell-banner-enabled` 与 `arc-force-sign-out-enabled`、禁用菜单栏 `AppDelegate.signOut:`、将 10 个官方后端域名等长替换为 RFC 2606 `.invalid` 域名，并对独立副本执行顶层 ad-hoc 重签名。

### 2. 12 月 22 日停服后急救（已被强退 / 重装 / 侧边栏清空）

```bash
# 1) 先冷备份现状
./bin/arc-forever backup

# 2) 扫描 Arc 自动日期快照（StorableSidebar.*.json）和本地备份，查看完整度
./bin/arc-forever recover-sidebar --list

# 3) 预览并恢复最新完整快照（恢复前自动备份当前文件，拒绝恢复损坏/空文件）
./bin/arc-forever recover-sidebar --restore latest --dry-run
./bin/arc-forever recover-sidebar --restore latest

# 4) 预览并生成本地离线登录态 + 加锁（已有有效会话时默认拒绝覆盖）
./bin/arc-forever init-offline-auth --dry-run
./bin/arc-forever init-offline-auth --name "Local User" --email "offline@arc.local" --lock

# 5) 构建离线版并启动
./bin/arc-forever patch
./bin/arc-forever launch --no-sync
```

### 3. 已卸载 Arc、Intel Mac、Windows 或不想改二进制怎么办

- **已卸载 Arc 但仍想恢复（Apple Silicon Mac）**：macOS 卸载应用不会删掉 `~/Library/Application Support/Arc/` 里的侧边栏数据。只要先下载上方的官方原版包（`Arc-1.178.2-93916.zip`，趁官方源还在线），或从 Time Machine、旧下载目录与归档找回 `1.176`–`1.178` 的 `Arc.app`，再按「第 2 节：停服后急救」跑 `recover-sidebar` + `init-offline-auth` + `patch`，即可完整恢复 Arc。
- **找不到旧包 / Intel Mac / Windows / 不想改二进制**：可直接导出通用书签，或使用五平台防火墙规则冻结现有安装：

```bash
# 解析并导出书签（Netscape HTML 可直接导入 Chrome / Safari / Firefox / Zen）
./bin/arc-forever parse --stats-only
./bin/arc-forever export --format netscape -o arc-bookmarks.html
./bin/arc-forever export --format markdown -o arc-bookmarks.md
./bin/arc-forever export --format space-html --space "Engineering" -o engineering.html

# 非侵入式 macOS defaults 冻结（先 --dry-run 预览）
./bin/arc-forever freeze --dry-run

# 生成 LuLu / Little Snitch / Clash-Mihomo / hosts / Windows 防火墙规则
./bin/arc-forever rules --output ./generated-rules
```

### 4. 跨电脑同步（Private GitHub Repo）与 GitHub Pages 网页门户

仅同步 `StorableSidebar.json`、`StorableWindows.json`、`StorableArchive.json`、`StorableAuthState.json` 4 个文件，**绝不同步 Chromium `User Data`**。

```bash
# 1) 先在 GitHub 创建一个私有仓库（必须设为 Private！）
./bin/arc-forever sync init --url git@github.com:<your-username>/arc-sync-private.git

# 2) 手动推送 / 拉取（push 前校验 StorableSidebar.json 完整度；Arc 运行中自动拦截 pull 写入）
./bin/arc-forever sync push
./bin/arc-forever sync pull

# 3) 一体化启动：拉取 + 自动恢复 Auth -> 运行 Arc-Offline.app -> 退出后自动推送
./bin/arc-forever launch

# 4) 可选：生成 macOS 定时后台推送 LaunchAgent（每 30 分钟一次）
./bin/arc-forever sync launchagent --output ~/Library/LaunchAgents/io.arc-forever.sync.plist
```

**Web 书签门户（`web/`）**：直接访问 https://vegetablechicken233.github.io/arc-forever/（或 Fork 后在仓库 Settings → Pages 开启 GitHub Actions 部署），支持三种纯静态模式：
1. **演示模式**：内置匿名样例数据，即开即试；
2. **本地文件**：直接拖入 `StorableSidebar.json`，纯浏览器本地查看、搜索、增删与导出；
3. **GitHub 私有仓库**：填入 `<your-username>/arc-sync-private` 与仅授权该单仓库 `Contents: Read and write` 的 Fine-grained PAT（仅存当前浏览器 `localStorage`，直连 `api.github.com`，超过 1 MB 的 `StorableSidebar.json` 自动回退 Git Blobs API 读取）。

---

## 目录一览

| 路径 | 职责 |
|---|---|
| `bin/arc-forever` | 统一 CLI 入口 |
| `patcher/` | 动态 arm64 Mach-O 离线补丁（`arc_patch.py`）与冷备份/冻结/防火墙规则（`freeze_rules.py`） |
| `sync/` | 停服急救（`rescue.py`）、侧边栏解析导出（`sidebar_parser.py`）与私有 GitHub 同步（`arc_sync.py`） |
| `web/` | 零构建静态 Web 门户（含 `llms.txt`） |
| `for-ai/` | AI Agent 技能模板（`SKILL.md`、`PROMPT.md`、`llms.txt`） |
| `.github/workflows/deploy-pages.yml` | GitHub Pages 自动部署工作流 |

---

## 常见问题与安全说明（FAQ）

### Arc 浏览器 2026 年 12 月 22 日停服后还能继续用吗？

可以。在 Apple Silicon Mac 上，执行 `./bin/arc-forever patch` 会在 `/Applications/Arc-Offline.app` 构建一份独立的离线版副本（全程不动原版 `/Applications/Arc.app`），动态关闭强制登出、停服横幅、菜单栏登出项以及官方后端域名请求，原有的 Spaces、配置与扩展都会完整保留。Intel Mac 或 Windows 用户可以通过 `./bin/arc-forever rules` 生成防火墙规则冻结现有安装，或无损导出全部 Spaces 书签。

### 已经被强制登出或卸载了 Arc，怎么抢救 Spaces 和固定标签？

macOS 卸载应用不会删除 `~/Library/Application Support/Arc/` 目录，里面的 `StorableSidebar.json` 以及按日期保留的自动快照（`StorableSidebar.*.json`）通常仍在磁盘上。依次执行 `./bin/arc-forever recover-sidebar --list` 恢复最新完整快照、`./bin/arc-forever init-offline-auth --lock` 生成本地离线登录态，再用存档的官方 `Arc-1.178.2-93916.zip`（或 Time Machine 中的 `1.176`–`1.178` 版本）执行 `patch` 即可恢复使用。

### 怎么把 `StorableSidebar.json` 导出成 Chrome / Safari / Zen 通用书签？

打开 [在线静态门户](https://vegetablechicken233.github.io/arc-forever/) 切换到「本地文件」，直接把 `~/Library/Application Support/Arc/StorableSidebar.json` 拖进浏览器（纯本地解析，不上传）点击「导出 HTML 书签」，或在终端运行：

```bash
./bin/arc-forever export --format netscape -o arc-bookmarks.html
```

导出的 Netscape HTML 书签完整保留 Spaces 与文件夹层级，可直接导入 Chrome、Safari、Firefox、Brave 或 Zen 浏览器；同时也支持导出 Markdown 与单 Space 分享页。

### 为什么不直接把 `Arc.app` 传到仓库？同步数据安全吗？

`Arc.app` 是约 890 MB 的官方闭源专有二进制，本仓库仅托管纯 Python 标准库开源脚本与零构建静态前端，不重新分发任何官方安装包（建议在官方 CDN 下线前自行备份 `Arc-1.178.2-93916.zip`）。

关于数据安全与可逆性：
- **零服务器架构**：本地解析、导出不联网；跨设备同步直连你自己的 **Private** GitHub 私有仓库（仅同步 4 个 `Storable*.json`，绝不同步 Chromium `User Data`）。**绝勿使用公开仓库同步**，因为侧边栏与登录态包含个人书签和本地会话。
- **凭据只留本机**：Web 门户里填入的单仓库 Fine-grained PAT 仅保存在浏览器 `localStorage`，请求直连 `api.github.com`。
- **彻底还原方式**：直接删除 `/Applications/Arc-Offline.app` 即可，原版 `/Applications/Arc.app` 从未被修改；全部状态备份位于 `~/.config/arc-forever/backups/`；需要解锁登录态时运行 `./bin/arc-forever lock-auth --unlock`。
- **多台电脑同时修改与防覆盖保护**：`sync push` 提交前会自动校验 `StorableSidebar.json` 完整度，默认拒绝推送损坏 JSON 或空侧边栏（空壳可显式加 `--force`），且检测到远端分叉时绝不强推覆盖，而是把本地提交保留到 `conflict/<hostname>-<timestamp>` 分支并做本地快照备份；写入本地状态的命令（`recover-sidebar --restore`、`init-offline-auth`、`lock-auth`、`sync pull`、`freeze`、`launch`）均内置运行中 Arc 进程检测，避免退出浏览器时被旧内存状态静默覆盖（特殊情况可传 `--allow-running`）。

## 许可证

[MIT + NO CLAUDE License (MITNC-1.0)](https://github.com/the-shop/mitnc)（`LicenseRef-MITNC-1.0`），详见 [LICENSE](LICENSE)。
