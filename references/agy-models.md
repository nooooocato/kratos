# Antigravity 宿主模型 × 思考档位速查（Council 配席 & Swarm/特种兵分档）

> **快照**：`2026-12`｜**铁律**：仅供主理人查阅，**严禁注入辩论席、`/swarm` 写手或特种兵 prompt**；以当次宿主实查列表为准，表外新模型直接摊牌。

## 1. 模型 × 思考档位边界（故障机理优先）

| 模型（额度） | 可用档位 | 强项 | 核心雷区 | Kratos 适配 |
| :--- | :--- | :--- | :--- | :--- |
| **Gemini Neon**（共享） | `Low`/`Medium`/`High`(默)/`XHigh` | `High` 稳快；`XHigh` 旗舰推理与最低编造；空闲 `10m` 缓存稳 `85%–91%` | `Low` 断崖；`XHigh` 200K+ 烧额快 | Coordinator（`High`）、核心写手、`toolsmith`、终局冷审、议会 `red-team`、仓内 R0（`Med/High`） |
| **Gemini Carbon**（共享） | `Low`/`Medium`(默)/`High` | `Medium` 闭卷幻觉最低（`4.2%`）；`High` 安全/CWE 旗舰 | 最慢；`Low`(19.8%)/`High`(11.4%) 幻觉反升 | 外源/文献 `librarian` 与外源 R0 选 `Medium`；高危安全/并发冷审或议会 `red-team` 选 `High` |
| **Gemini Helium**（全计划） | `Low`/`Medium`/`High`(默)/`XHigh` | 极快、长文检索准、少复读；`XHigh` 擅跨文件重构 | `Low`/`Medium` 陡降；幻觉 ~18%；**空闲 `2–3m` 缓存过半驱逐，`>=4m` 归零** | **Fast 档**：`recon`、每波 `integrator`、快测写手/`fixer`/E2E；**禁长等主控/裁判/红测** |
| ~~**Gemini Hydrogen**~~ *(停用)* | - | - | 已由 Helium 替代 | **全场景禁用**（Hook 拦截） |
| **Claude Opus 5.5**（独立额度） | `Low`/`Medium`(默)/`High` | 开放破题、多模态与跨家族异构强 | 额度耗尽不回退 Gemini；闭卷爱猜答 | **日常禁用**；仅议会 `ambitious`（`High`）或用户点名 |
| **Claude Sonnet 5.5**（独立额度） | `Low`/`Medium`(默)/`High` | `High` 清晰边界编码/前端重构强 | `Medium` 陡降；无回退 | **日常禁用**；仅议会或 `/swarm` 经确认启用（`High`） |
| **Orchestrator (Neon/Carbon)** | 固定组合 | 单会话规划+执行 | 每 30 步切 Plan Mode 断 `/swarm` 并破缓存 | 仅人类直选；**禁做 Coordinator/议会单席/worker** |

## 2. 日常研发：三档路由（Fast / Judge / Special 白名单）

<!-- Provisional: 3档收束、Fast长等待升Neon与单栈非核心Judge放行Neon(High)待3-5条真实轨agy-telemetry compare验真 -->
- **显式选档与 Hook 边界**：
  - 覆盖宿主默认继承：`kratos_hook` 对 `invoke_subagent` 与 `swarm(add|model)` 机械要求传**含显式档位的完整模型名**，
    拦截 `Hydrogen`、`Orchestrator`、各家族 `Low`、`Helium/Sonnet Medium` 与无档位/短别名（`inherit`/`auto`/`default`/`flash`/`pro`/`fast`/`lite`/`sonnet`/`opus`/`haiku`）。
  - **两项豁免**：`swarm(fork)` 仅豁免缺省 `model` 保 KV 缓存；
    `invoke_subagent(TypeName="browser")` 豁免 `Model="flash"`（仅限普通网页浏览，**严禁用 `browser` 替代 Judge 档 `playtester.md`**）。
  - 日常一律在 **Gemini** 内显式选档，未经点名不动 Claude；开 `/swarm` 须经同意并亮明 `分片/裁判 → 档位` 及红锁分流。
- **1. Fast 档（`Gemini Helium (High)`，复杂跨文件重构可升 `XHigh`）**：
  - 适用：`recon`/仓内只读查证、每波新起 `integrator`（**波毕即 `kill`**）、门禁 `<120s` 的正交写手、机械 `fixer` 与既有套路 E2E。
  - **缓存防倒挂**：反复等长构建/验证（`>=180s`）的持久写手/`fixer`，或连卡 2 轮未收敛者，升 `Gemini Neon (High)`。
- **2. Judge 档（常规档 `Gemini Neon (High)` / 顶档 `Gemini Neon (XHigh)`，禁派 Fast/Helium）**：
  - 常规档底线：全部 `red-tester`、`e2a-verifier`、`playtester`、`toolsmith`、多模块 `skeleton` 与核心并发/状态机写手。
  - **顶档锁死**：首次 Final 6 轴冷审、多栈改动、`Review Fixes` 累计 `>2` 轮，或凡触核心并发/安全/公开契约/`[red_lock]`/可见交互 diff，锁 **`Gemini Neon (XHigh)`**（高危安全/并发可配 `Gemini Carbon (High)`）。
  - **单栈非核心放行**：`Review Fixes` 累计仍属单栈非核心且 `<=2` 轮（零共享协议/安全/并发/契约/`[red_lock]`/可见交互变更，含 HITL #4 前增量轮与后置单栈 hotfix），放行 **`Gemini Neon (High)`**。
- **3. Special 白名单（`Gemini Carbon` 仅限以下，表外不用）**：
  - 外源/文献 `librarian` 与外源 R0 用 **`Gemini Carbon (Medium)`**（纯仓内 `librarian` 可选 `Gemini Neon (Medium)`/`High`）；高危安全/并发冷审与议会 `red-team` 用 **`Gemini Carbon (High)`**。

## 3. `kratos-council` 开席配席（开席前亮表确认）

- **情景 A｜`/swarm` 可用且用户确认启用 Claude**：
  - `fact-checker`（R0）：仓内 `Gemini Neon (Medium)`/`High`（极速 `Gemini Helium (High)`；外源 `Gemini Carbon (Medium)`）
  - `solver-pragmatic`：`Gemini Helium (XHigh)`（清晰前端可选 `Claude Sonnet 5.5 (High)`） · `solver-ambitious`：`Claude Opus 5.5 (High)` · `red-team`：`Gemini Neon (XHigh)` 或 `Gemini Carbon (High)`
- **情景 B｜仅 Gemini（默认安全配置；未点名 Claude、缺额或退 `invoke_subagent`）**：
  - R0 同情景 A；`solver-pragmatic`：`Gemini Helium (XHigh)` · `solver-ambitious`：`Gemini Neon (High)`/`XHigh`（错开换 `Gemini Carbon (High)`） · `red-team`：`Gemini Neon (XHigh)` 或 `Gemini Carbon (High)`
- **追问防火墙（`q-<topic>` / `q-blind`，禁入看板，隔离 `invoke_subagent`）**：
  - `Gemini Neon (High)`/`XHigh`（跨家族盲算另开冷窗）；单方案审计 R0 同上，2–3 席 `red-team` 混配 `Gemini Neon (XHigh)` + `Gemini Carbon (High)` + 获同意时的 `Claude Opus 5.5 (High)`。
