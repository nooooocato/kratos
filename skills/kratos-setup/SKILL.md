---
name: kratos-setup
description: >-
  在新项目或已有仓库初始化 Kratos 仓内微内核（AGENTS.md、PROTOCOL.md、现状/野心分离与知识库/决策索引）时使用；
  不涉及日常 Track 规划或业务代码开发。
---

# Kratos Setup（一次性播种机）

把极薄、可裸机迁移的 `kratos/` 账本与 `AGENTS.md` 种进当前仓库，播完后本技能退居幕后——**绝不把初始化步骤写进仓库污染日常上下文**。

## 1. 先扫真相，再开口
- **已有老项目（Brownfield）**：零请示直接只读扫描 `git status`（提前发现与构建/配置文件冲突的未提交 WIP）、仓库结构、构建/测试配置、CI、既有文档（`README`、`AGENTS.md`、`conductor/` 等）与最近 Git 历史。重点抓出**“旧文档写的 vs 代码实际跑的”冲突点**。
- **新建空项目（Greenfield）**：缺 `.git` 先 `git init`；只发 **1 批高杠杆对齐问题（最多 3 问）**：(1) 核心问题、运行环境与 MVP 边界；(2) 首选技术栈与模块边界；(3) 远期野心与明确不做的事。

## 2. 一轮人类定调（Human-in-the-Loop #1）
输出一份精炼的播种草案，重点让人类拍板三件事（老项目直接基于代码事实给出推荐值）：
1. **`product.md` vs `product-ambitions.md` 切线**：哪些是当下 `[Live]` 与 5–10 条人话品味基线，哪些压进 `product-ambitions.md` 严禁当期抢跑。
2. **模块硬边界与真实外部裁判命令（`L0`–`L4`）**：只填当前仓库真实可跑的命令；若新仓或老仓尚未配齐该语言的严格版 Formatter/Linter 与编译器版本锁（如 `--release 25`、`CMAKE_CXX_STANDARD 23`、`-Werror`/`modernize-*`/`strict` 等），直接推荐并经人类同意后在落盘阶段配好挂进 `L2`（守 `Code Eats Prose`，把格式与机械规则交给工具而非写进文档）；老仓若开启严格规则会触发大量存量违例，仅先以基线/非阻断接入或把清债拆为后续首条 Track，绝不把 `setup` 拖成业务重构；确实不适用的层级直接删除。
3. **首批知识卡与专有 SOP（按需，禁预铺格式八股）**：绝不预铺缩进/命名类通用语法手册；但当项目需钉死特定语言版本的现代特性（如 15–25 行「新特性 vs 禁退化老写法」对照卡，对抗模型向旧语料退化），或存在高壁垒领域背景、专有工具链闭环与发版红线时，确认是否顺手派 `<plugin_dir>/references/specialists/librarian.md` 沉淀 1–3 张知识卡入 `kratos/knowledge/`，或创建精炼 SOP `kratos/guides/<topic>.md`（同步在 `AGENTS.md` 挂一行路径与触发时机）/ 宿主工具 Skill `.agents/skills/`。
- 呈现播种草案时，顶部先给 **3 行人话 Double-Check**（接入后会写入哪些目录 / 明确不改哪些旧文件 / 需人类确认的现状与野心切线）。

## 3. 落盘与验收
按插件 `assets/` 模板生成项目接地气的真实文件（**零未填 `<PLACEHOLDER>`**）：
- 根目录：`AGENTS.md`（尽量精简在 ~45 行以内；老仓已有 `AGENTS.md` 时合并保留既有红线，绝不覆盖丢失），并将 `AGENTS.local.md` 与 `.work/` 加入 `.gitignore`。
- `kratos/`：`PROTOCOL.md`（`<= 65` 行）、`product.md`、`product-ambitions.md`、`tech-stack.md`、`tracks.md`、`decisions/ACTIVE.md`、`decisions/archive/`、`knowledge/index.md`、`tracks/`、`archive/`。
- **重入合并与干净暂存**：若 `kratos/` 已存在（中断续跑或升级刷新），仅做差异合并——**严禁覆写既有 `tracks.md`、`decisions/`、`knowledge/` 与人类手写的 `product.md` 品味基线**；提交前核查 `git status`，若有未提交业务改动先提醒人类，且**仅显式暂存本次初始化/更新的 Kratos 与配置文件**（严禁 `git add -A` 混入业务 WIP）。
- **外部裁判检查**：核验 `AGENTS.md` 与 `PROTOCOL.md` 引用的活跃（L0/L1）文件均在盘上存在，跑一次最快的 `L0`（及本轮新配的 `L2` 检查；若老仓存量违例已拆往首条 Track，仅确认新配工具链可正常执行），然后提交 `chore(kratos): initialize repo micro-kernel`。
- 若仓库原本存在旧工作流目录（如 `conductor/`），默认保留原目录不破坏，只向人类说明如何按需迁移历史决策或归档。
