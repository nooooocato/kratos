---
name: kratos-setup
description: >-
  在新项目或已有仓库初始化 Kratos 仓内微内核（AGENTS.md、PROTOCOL.md、现状/野心分离与知识库/决策索引）时使用；
  不涉及日常 Track 规划或业务代码开发。
---

# Kratos Setup（一次性播种机）

把极薄、可裸机迁移的 `kratos/` 账本与 `AGENTS.md` 种进仓库，播完即退居幕后——不把初始化步骤写进仓库污染日常上下文。

## 1. 先扫真相，再开口
- **已有老仓（Brownfield）**：零请示只读扫 `git status`（提前避开与配置文件冲突的 WIP）、构建/测试/CI 配置、既有文档与近期 Git 历史，抓出“文档写的 vs 代码实际跑的”冲突点。
- **新建空仓（Greenfield）**：缺 `.git` 先 `git init`；只发 1 批高杠杆问题对齐：核心目标与 MVP 边界、技术栈与模块边界、远期野心与明确不做项。

## 2. 人类定调（HITL #1）
先在顶部给简洁人话 Double-Check（见 `PROTOCOL.md §4`），请人类拍板三件事（老仓直接基于事实给推荐值）：
1. **`product.md` vs `product-ambitions.md`（及交互项目可选 `journeys.md`）**：现状 `[Live]` 与 5–10 条人话品味基线、核心业务旅程（按需单放 `kratos/journeys.md`，不塞进 `product.md`） vs 远期野心（不抢跑）。
2. **模块边界、状态真相源（有状态应用按需）与真实裁判命令（`L0`–`L4`）**：只填当前可跑命令；暂缺可跑命令的层级保留行并标 `[TBD: bootstrap]`，确属永远不适用标 `N/A (<reason>)`（勿物理删行导致后续静默失明；`L1.5` 可选可删）；若缺严格版 Formatter/Linter 或编译器版本锁（如 `--release 25`、`CMAKE_CXX_STANDARD 23`、`-Werror`/`modernize-*`），经同意后顺手配进 `L2`（老仓若触发大量存量违例，仅先基线接入并把清债拆给首条 Track，不在 `setup` 里改业务代码）。
3. **首批知识卡与专有 SOP（按需）**：不预铺缩进/命名类通用语法手册；仅当需钉死特定语言版本现代特性（约 15–25 行「新特性 vs 禁退化老写法」卡）或存在高壁垒领域/专有工具闭环时，确认是否派 `librarian.md` 建卡入 `knowledge/` 或建 `kratos/guides/<topic>.md` / `.agents/skills/`。

## 3. 落盘与验收
- 按 `<plugin_dir>/assets/` 生成接地气的真实文件（`AGENTS.md`→仓根、`ACTIVE.md`→`kratos/decisions/`、`knowledge_index.md`→`kratos/knowledge/index.md`，其余含 `BACKLOG.md` 入 `kratos/`；`journeys.md` 仅交互项目按需创建，零未填 `<PLACEHOLDER>` / `<cmd>`）；老仓已有 `AGENTS.md` 时合并保留既有红线，并将 `AGENTS.local.md`、`.work/` 加入 `.gitignore`。
- **重入保护与干净暂存**：若 `kratos/` 已存在，仅做差异合并——**严禁覆写既有 `tracks.md`、`BACKLOG.md`、`decisions/`、`knowledge/`、人类手写的 `product.md` 品味基线与已拍板的 `journeys.md` 裁决**；提交前核查 `git status`，仅显式暂存本次初始化/更新文件，**不混入业务 WIP**。
- **验收提交**：核验 `AGENTS.md` / `PROTOCOL.md` 引用的活跃（L0/L1）文件存在，实跑最快已配 `L0`（空仓尚无代码则仅验账本入口）及新配 `L2` 工具链可执行性，提交 `chore(kratos): initialize repo micro-kernel`。旧工作流目录（如 `conductor/`）默认保留不破坏。
