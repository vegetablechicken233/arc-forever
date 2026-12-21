# AGENTS.md — arc-forever

## 项目边界与安全红线

- **严禁提交真实用户数据或官方二进制**：不得将 `~/Library/Application Support/Arc/Storable*.json`、真实个人书签/URL/邮箱/Token、本机个人路径或任何 `Arc.app` Mach-O 二进制写入仓库。测试统一使用 `tests/fixtures/` 与 `web/demo-sidebar.json` 中的匿名合成数据。
- **不直接修改系统原版软件与用户目录**：开发与测试过程中不得修改 `/Applications/Arc.app`、`/Applications/Arc-Offline.app`、`~/Library/Application Support/Arc/` 或 `~/Library/Preferences/`；对真实二进制和侧边栏文件的验证仅允许只读操作。
- **零第三方依赖与零服务器**：`patcher/`、`sync/` 必须仅使用 Python 3 标准库；`web/` 必须保持零构建纯静态 ES Module，可直接部署至 GitHub Pages。

## 目录职责

- `bin/arc-forever`：统一 CLI 入口，路由所有子命令。
- `patcher/arc_patch.py`：动态定位 arm64 Mach-O 目标（禁止硬编码单版本偏移；任何关键模式缺失或歧义必须 fail-closed 中止）。
- `patcher/freeze_rules.py`：非侵入式冷备份、macOS `defaults` 冻结，以及 5 平台防火墙/分流规则生成。
- `sync/rescue.py`：停服后急救工具，支持 `init-offline-auth`（生成并锁定本地 `StorableAuthState.json`）与 `recover-sidebar`（扫描并安全恢复 `StorableSidebar.*.json` 及备份快照）。
- `sync/sidebar_parser.py`：解析 `StorableSidebar.json` 并导出 JSON、Netscape HTML、Markdown 和单 Space 分享页 HTML。
- `sync/arc_sync.py`：基于私有 GitHub 仓库（Git）同步 4 个 `Storable*.json`（绝不同步 `User Data`），支持冲突分支/快照、`StorableAuthState.json` 自动恢复、`launch` 包装与 LaunchAgent 生成。
- `web/`：零构建静态 SPA，支持演示、本地拖拽、直连 GitHub 私有仓库（Fine-grained PAT 仅存 `localStorage`），并同步发布 `web/llms.txt`。
- `for-ai/`：AI Agent 集成模板（`SKILL.md`、`PROMPT.md`、`llms.txt`）；`web/llms.txt` 必须与 `for-ai/llms.txt` 保持一致。
- `.github/workflows/deploy-pages.yml`：GitHub Pages 自动部署工作流，发布 `web/`。

## 测试与核查命令

```bash
python3 -m unittest discover -s tests -v
node --check web/parser.js && node --check web/app.js
./bin/arc-forever inspect /Applications/Arc.app
./bin/arc-forever recover-sidebar --list
```

改动 `patcher/arc_patch.py` 必须保证在真实 `Arc.app` 上 `inspect` 只读通过，且 `tests/test_patcher.py` 中的 fail-closed 用例全部通过。改动 `for-ai/llms.txt` 时，必须同步更新 `web/llms.txt`。
