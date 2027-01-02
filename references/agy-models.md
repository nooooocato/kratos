# Antigravity 宿主模型 × 思考档位速查（Council 配席 & Swarm/特种兵分档）

> **快照**：`2026-12`｜**铁律**：仅供主理人查阅，**严禁注入辩论席、`/swarm` 写手或特种兵 prompt**；以当次宿主实查列表为准，表外新模型直接摊牌。

## 1. 模型 × 思考档位边界（故障机理优先）

| 模型（额度） | 可用档位 | 强项 | 核心雷区 | Kratos 适配 |
| :--- | :--- | :--- | :--- | :--- |
| **Gemini Neon**（共享） | `Low`/`Medium`/`High`(默)/`XHigh` | `High` 稳快；`XHigh` 旗舰推理与最低编造；空闲 `10m` 缓存稳 `85%–91%` | `Low` 断崖；`XHigh` 200K+ 烧额快且大测套生成易超时（`>300s`） | Coordinator（`High`）、核心写手、`toolsmith`、终局冷审、高危红测、议会 `red-team`、仓内 R0（`High`） |
| **Gemini Carbon**（共享） | `Low`/`Medium`(默)/`High` | `Medium` 闭卷幻觉最低（`4.2%`）；`High` 安全/CWE 旗舰 | 最慢；`Low`(19.8%)/`High`(11.4%) 幻觉反升 | 外源/文献 `librarian` 与外源 R0 选 `Medium`；高危安全/并发冷审或议会 `red-team` 选 `High` |
| **Gemini Helium**（全计划） | `Low`/`Medium`/`High`(默)/`XHigh` | 极快、单价为 Neon `0.5×`；`High` 清晰规格同题准确率平 `Neon High`（快 `2.3×`/省 `2.6×`）；空闲 `10m+` 缓存稳 `92%–98%` | `Low`/`Medium` 陡降；`XHigh` 思考 Token 达 `High` 的 `2–3×`（中等题反慢于 `Neon High`）；开放模糊决策弱于旗舰 | **Fast 档**：`recon`、全部 `integrator`、正交写手/`fixer`/常规红测、非高危中间 `e2a`；**禁主控、Final 6 轴审与高危红测** |
| ~~**Gemini Hydrogen**~~ *(停用)* | - | - | 已由 Helium 替代 | **全场景禁用**（Hook 拦截） |
| **Claude Opus 5.5**（独立额度） | `Low`/`Medium`(默)/`High` | 开放破题、多模态与跨家族异构强 | 额度耗尽不回退 Gemini；闭卷爱猜答 | **日常禁用**；仅议会 `ambitious`（`High`）或用户点名 |
| **Claude Sonnet 5.5**（独立额度） | `Low`/`Medium`(默)/`High` | `High` 清晰边界编码/前端重构强 | `Medium` 陡降；无回退 | **日常禁用**；仅议会或 `/swarm` 经确认启用（`High`） |
| **Orchestrator (Neon/Carbon)** | 固定组合 | 单会话规划+执行 | 每 30 步切 Plan Mode 断 `/swarm` 并破缓存 | 仅人类直选；**禁做 Coordinator/议会单席/worker** |

## 2. 日常研发：三档路由（Fast / Judge / Special 白名单）

- **显式选档与 Hook 边界**：
  - `kratos_hook` 对 `invoke_subagent` 与 `swarm(add|model)` 机械要求传**含显式档位的完整模型名**并拦截禁用档（报错自解释）。
  - **两项豁免**：`swarm(fork)` 豁免缺省 `model` 保 KV 缓存；`invoke_subagent(TypeName="browser")` 豁免 `Model="flash"`（仅限普通网页浏览，**严禁用 `browser` 替代 Judge 档 `playtester.md`**）。
  - 日常一律在 **Gemini** 内显式选档，未经点名不动 Claude；开 `/swarm` 须经同意并亮明 `分片/裁判 → 档位` 及红锁分流。
- **1. Fast 档（Fast 默认：`Gemini Helium (High)`；Fast 深度：`Gemini Helium (XHigh)`，按需不默认）**：
  - **`Fast 默认`（`High`）**：**常规清晰规格整 Phase 单写手（`invoke_subagent(self)` 继承 `agy-fast` MCP）**、`recon`、**全部 `integrator`**（2-Bounce 复杂分诊升 `Judge 常规`）、正交写手、单模块 `skeleton`、常规 `Review Fixes` `fixer`、套路 E2E、独立手测清单、**非高危清晰 `spec` `red-tester`**。
  - **`Fast 深度`（`XHigh`，按需）**：跨 `>=3` 模块清晰规格整 Phase 单写手、多模块 `skeleton`、首轮未收敛 `fixer`、**非高危且 Fast 写手中间 Phase `e2a-verifier`**、审后单栈增量 `Review Fixes` 冷复验。
  - **复用与升档**：同 Phase 空闲 `<10m` 可复用热缓存；连卡 2 轮或触高危/模糊规格时保留已绿提交、仅弃脏改动（先核 `toolsmith`）再升 `Judge 常规`（禁跨模型指导；写手升 Judge 时冷验同步升 `Judge 常规`）。
- **2. Judge 档（Judge 常规：`Gemini Neon (High)`；Judge 顶档：`Gemini Neon (XHigh)`）**：
  - **`Judge 常规`（`Neon High`）**：主对话与 Coordinator（高耦合/核心架构/小 Phase 可热缓存直接写完）、高危域（**安全/权限/沙箱/并发/复杂状态机/高危交互/不可逆数据/公开契约**）`red-tester`、核心并发/安全/未定细则写手、`toolsmith`、`playtester`（高危视觉/状态争议才升顶档）、**高危或 Judge 写手中间 Phase `e2a-verifier`、全量 `Review Fixes` 冷复验与全部 Final 6 轴冷审（保留与 Fast 写手的跨模型异构防盲区）**。
  - **`Judge 顶档`（`Neon XHigh`，高危安全/并发可配 `Gemini Carbon (High)`）**：仅限涉**高危安全/权限/沙箱、核心并发/竞态、不可逆数据或公开协议契约**的 Final 6 轴冷审、议会 `red-team`，或被审写手本身跑 `Judge 顶档` / `Review Fixes` 累计 `>2` 轮 / `Judge 常规` 死胡同升级接管时；**严禁作为常规主控、`red-tester` 大测套生成或常规 `coder`/`fixer`**（慢且成本 `4–5×`）。
- **3. Special 白名单（`Gemini Carbon` 仅限以下，表外不用）**：
  - 外源/文献 `librarian` 与外源 R0 用 **`Gemini Carbon (Medium)`**（纯仓内 `librarian` 可选 `Gemini Neon (Medium)`/`High`）；高危安全/并发冷审与议会 `red-team` 用 **`Gemini Carbon (High)`**。

## 3. `kratos-council` 开席配席（开席前亮表确认）

- **情景 A｜`/swarm` 可用且用户确认启用 Claude**：
  - `fact-checker`（R0）：仓内 `Gemini Neon (High)`（极速量化统计 `Gemini Helium (High)`；外源 `Gemini Carbon (Medium)`）
  - `solver-pragmatic`：`Gemini Helium (XHigh)`（清晰前端可选 `Claude Sonnet 5.5 (High)`） · `solver-ambitious`：`Claude Opus 5.5 (High)` · `red-team`：`Gemini Neon (XHigh)` 或 `Gemini Carbon (High)`
- **情景 B｜仅 Gemini（默认安全配置；未点名 Claude、缺额或退 `invoke_subagent`）**：
  - R0 同情景 A；`solver-pragmatic`：`Gemini Helium (XHigh)` · `solver-ambitious`：`Gemini Neon (High)`/`XHigh`（错开换 `Gemini Carbon (High)`） · `red-team`：`Gemini Neon (XHigh)` 或 `Gemini Carbon (High)`
- **追问防火墙（`q-<topic>` / `q-blind`，禁入看板，隔离 `invoke_subagent`）**：
  - `Gemini Neon (High)`/`XHigh`（跨家族盲算另开冷窗）；单方案审计 R0 同上，2–3 席 `red-team` 混配 `Gemini Neon (XHigh)` + `Gemini Carbon (High)` + 获同意时的 `Claude Opus 5.5 (High)`。
