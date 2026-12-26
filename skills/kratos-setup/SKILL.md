---
name: kratos-setup
description: >-
  初始化 Kratos 仓内微内核，或在已含 kratos/PROTOCOL.md 的仓库换机补检工具链时使用；
  不涉及日常 Track 规划、业务代码开发或自动全局装包。
---

# Kratos Setup（一次性播种与换机快检）

把极薄、可裸机迁移的 `kratos/` 账本与 `AGENTS.md` 种进仓库，播完即退居幕后。

## 1. 先扫真相与工具链
<!-- Provisional: 换机快检免进 HITL #1 与裸机核对流程待真实业务轨验证 -->
- **老仓 / 换机（Brownfield）**：只读扫 `git status`（避开 WIP）、构建/测试/CI、文档与 Git 历史抓冲突。若 `kratos/` 已完整且本次只是换机补检，查完工具链与最快 `L0` 后**直接退出，不进 HITL #1**（有缺口则报清单即停；全部就绪且有活跃轨则交回 `kratos-work`）。
- **空仓（Greenfield）**：先验 `git --version`（缺 `git` 先暂缓落盘提交，有再 `git init`）；用 1 批问题对齐目标与 MVP、技术栈与边界、远期野心与不做项。
- **裸机核对（零全局装包）**：探活时保留宿主代理（不要清空）；按需检查 `git`/`python`（Windows 下用 `Get-Command` 避开 `WindowsApps` 假入口，并排查是否已装但未进 `PATH`）及目标运行时 `--version`。遇到缺失工具时**禁止自动全局装包或闭卷拼包管理命令**，只列出「缺失能力 + 官方安装入口 + 装完重开宿主刷新 `PATH`」清单（工作区内 `.venv` 或 dev 依赖须先获批）。

## 2. 人类定调（HITL #1）
先顶置人话 Double-Check（`PROTOCOL.md §4`），拍板三件事（老仓基于事实给推荐值）：
1. **`product.md` vs `product-ambitions.md`（交互可选 `journeys.md`）**：`[Live]` 现状与 5–10 条品味基线、核心旅程 vs 远期野心（禁抢跑）。
2. **模块边界、状态真相源（按需）与裁判命令（`L0`–`L4`）**：只填当前可跑命令，暂缺标 `[TBD: bootstrap]`，永不适用标 `N/A (<reason>)`（**禁占位空壳洗白**）；严格 Lint/版本锁（`L2`）在工具已就位且经人类同意时可顺手做基线接入（老仓存量清债留给首轨，不在 `setup` 里改业务代码），否则留到首条编码轨的 M0 补齐。
3. **首批知识卡与专有 SOP（按需）**：不预铺通用语法手册；仅钉死特定版本现代写法或高壁垒工具闭环时，确认派 `librarian.md` 入 `knowledge/` 或建 `kratos/guides/<topic>.md` / `.agents/skills/`。

## 3. 落盘与验收
- 按 `<plugin_dir>/assets/` 落盘（`AGENTS.md`→仓根、`ACTIVE.md`→`kratos/decisions/`、`knowledge_index.md`→`kratos/knowledge/index.md`，其余含 `BACKLOG.md` 入 `kratos/`；`journeys.md` 按需；零未填 `<PLACEHOLDER>` / `<cmd>`）；老仓合并保留 `AGENTS.md` 红线，`AGENTS.local.md` 与 `.work/` 入 `.gitignore`。
- **重入保护**：`kratos/` 已存在仅差异合并——**禁覆写 `tracks.md`、`BACKLOG.md`、`decisions/`、`knowledge/`、手写 `product.md` 品味基线与已拍板 `journeys.md`**；仅显式暂存本次文件，不混 WIP。
- **验收提交**：核对活跃 L0/L1 引用存在，**仅实跑最快已配的 `L0`**（重型编译仓可单用例快筛，不要在 `setup` 里跑 `L2`/`L4` 重构建；空仓仅验账本；缺命令直接报缺口、**禁止降级 `§5`**），若本轮新配了 `L2` 再做一次轻量探活；有文件改动时提交 `chore(kratos): initialize repo micro-kernel`（重入零改动免提交）。保留旧工作流目录（如 `conductor/`）。
