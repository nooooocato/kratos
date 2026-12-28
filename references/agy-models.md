# Antigravity 宿主模型 × 思考档位速查（Council 配席 & Swarm/特种兵分档）

> **快照日期**：`2026-12`｜**使用铁律**：仅供 Kratos 主理人调度查阅，**严禁注入辩论席、`/swarm` 写手或特种兵 prompt**；始终以当次宿主实查可用列表为准，表外新模型/新档位直接向用户摊牌，严禁臆造。

## 1. 全宿主模型 × 思考档位边界（保留故障机理，去跑分水分）

| 模型（额度） | 可用档位 | 甜点与强项 | 核心雷区与故障机理 | Kratos 适配角色 |
| :--- | :--- | :--- | :--- | :--- |
| **Gemini Neon**（共享 Gemini） | `Low`/`Medium`/`High`(默认)/`XHigh` | `High` 性价比高且快；`XHigh` 旗舰代码与推理、最低编造率；长上下文缓存保活强（空闲 `10m` 内稳在 `85%–91%`） | `Low` 能力断崖下跌；`XHigh` 耗时重且 200K+ 叠加上下文烧额快 | **`/swarm` Coordinator（首选 `High`）**、核心写手、`toolsmith`、终局 6 轴审、议会 `red-team` & 仓内 R0（`Med/High`） |
| **Gemini Carbon**（共享 Gemini） | `Low`/`Medium`(默认)/`High`（无 XHigh） | `Medium` 闭卷幻觉全场最低（`4.2%`）；`High` 安全/CWE 旗舰 | 全场最慢（高 TTFT）；**`Low`（19.8%）与 `High`（11.4%）幻觉反升**；仓内只读 R0 跑 `Medium` 偏慢贵 | **外源/文献 `librarian` 与高风险外源 R0 首选 `Medium`**；高危安全/并发终局冷审或议会 `red-team` 选 `High` |
| **Gemini Helium**（全计划） | `Low`/`Medium`/`High`(默认)/`XHigh` | 极快、长上下文检索准、少复读文件；`XHigh` 胜任复杂跨文件重构 | `Low`/`Medium` 陡降；**闭卷幻觉 ~18%**；**缓存短寿实测红线：空闲 `2–3m` 过半驱逐，`>=4m` 82%–88% 归零**（等待长门禁反致成本倒挂） | **Fast 档主力**：`recon`、每波新起 `integrator`、快门禁常规写手/机械 `fixer`/E2E；**禁做长等待 Coordinator、裁判或红测** |
| ~~**Gemini Hydrogen**~~ *(停用)* | - | - | 已由 Helium 替代 | **全场景禁用**（Hook 机械拦截） |
| **Claude Opus 5.5**（独立伙伴额度） | `Low`/`Medium`(默认)/`High` | 开放破题、多模态与跨家族异构视角极强 | 独立额度**耗尽不自动回退 Gemini**；闭卷积极猜答（低非幻觉率） | **日常特种兵默认禁用**；仅议会跨家族 `ambitious`（`High`）或用户显式点名启用 |
| **Claude Sonnet 5.5**（独立伙伴额度） | `Low`/`Medium`(默认)/`High` | `High` 清晰边界编码/前端重构强且快 | `Medium` 能力陡降；独立额度无回退 | **日常特种兵默认禁用**；仅议会或 `/swarm` 经用户确认启用（`High`） |
| **Orchestrator (Neon/Carbon)** | 固定组合 | 单会话规划+执行自动交接 | 内部自动切模型破坏单席纯粹性；**每 30 步强制切 Plan Mode 打断 `/swarm` 并击穿跨模型缓存** | 仅适合人类单会话直选；**禁做 `/swarm` Coordinator、议会单席或子 worker** |

## 2. 日常研发：三档路由（Fast / Judge / Special 白名单）

<!-- Provisional: 3档收束、Fast长等待升Neon与r2+单模块Judge放行Neon(High)待3-5条真实轨agy-telemetry compare验真 -->
- **默认边界**：**本表覆盖宿主原生 `/swarm`「省略 `model` 默认继承父模型」惯例**（`kratos_hook` 对 `invoke_subagent` 与 `swarm(add|model)` 机械要求显式传模型名并拦 `Hydrogen`/`Orchestrator`/`Carbon Low`；`fork` 仅豁免缺省模型以保 KV 缓存）。日常研发一律在 **Gemini 系列**内显式选档，未经用户点名不动 Claude。启用 `/swarm` 须经同意并亮明 `分片/裁判 → 档位` 及红锁分流表。*(别名受限时按 `flash`/`pro` 回退。)*
  1. **Fast 档（`Gemini Helium (High)`，复杂跨文件重构可升 `XHigh`）**：`recon`/仓内只读查证、每波新起 `integrator`（**波毕即退，禁跨波复用**）、门禁较快（`<120s`）的常规正交写手、机械 `fixer` 与既有套路 E2E 脚本写手。**缓存防倒挂**：凡需反复等待长耗时构建/验证（约 `>=180s`，轻档缓存过半驱逐）的持久写手/`fixer`，或连卡 2 轮未收敛者，升入 Judge 档 `Neon (High)`。
  2. **Judge 档（底线 `Gemini Neon (High)`，禁派 Fast/Helium）**：全部 `red-tester`、`e2a-verifier`、`playtester`、`toolsmith`、跨多模块 `skeleton` 与核心并发/状态机写手。
     - **风险升档**：**无论中间或 Final Phase，凡触核心并发/安全/公开协议 diff 或 Final 6 轴终局冷审，一律升 `Gemini Neon (XHigh)`**（高危安全/并发可加配或直选 `Gemini Carbon (High)`）；
     - **局部复验豁免**：`Review Fixes` r2+ 且仅改单模块（零 `spec`/锁测/安全/并发变更）的定向复验（含该类单模块修复后的末轮全栈复验），放行 **`Gemini Neon (High)`**，不再锁死顶档；首次 Final 6 轴冷审与任何核心/安全/协议改动仍锁 `Neon (XHigh)`。
  3. **Special 白名单（`Gemini Carbon` 仅限以下用途，表外一律不用）**：外源/开放文献 `librarian` 与高幻觉风险外源 R0 用 **`Gemini Carbon (Medium)`**（纯仓内 `librarian` 求快可选 `Neon (Medium/High)`）；高危安全/并发终局冷审与议会 `red-team` 用 **`Gemini Carbon (High)`**。

## 3. `kratos-council` 开席配席速查（开席前亮表确认；别名受限时括号回退并明示）

- **情景 A｜`/swarm` 可用且用户明确确认启用 Claude 独立额度**
  - `fact-checker`（R0）：仓内实证 **`Gemini Neon (Medium/High)`**（极速可选 `Helium (High)`；外源高幻觉选 `Carbon (Medium)`）
  - `solver-pragmatic`：`Gemini Helium (XHigh)`（前端/清晰边界可选 `Claude Sonnet 5.5 (High)`）
  - `solver-ambitious`：`Claude Opus 5.5 (High)`
  - `red-team`：`Gemini Neon (XHigh)`（安全/协议向可选 `Gemini Carbon (High)`）
- **情景 B｜仅用 Gemini 系列（默认直开安全默认；未点名 Claude、缺额或退回 `invoke_subagent` 选此）**
  - `fact-checker`（R0）：同情景 A（受限时 `pro`/`flash`）
  - `solver-pragmatic`：`Gemini Helium (XHigh)`（`pro`） · `solver-ambitious`：`Gemini Neon (High/XHigh)`（错开可换 `Carbon (High)`） · `red-team`：`Gemini Neon (XHigh)` 或 `Gemini Carbon (High)`（`pro`）
- **追问防火墙（`q-<topic>` / `q-blind`，禁进 `/swarm` 看板，一次性隔离 `invoke_subagent`）**：`Gemini Neon (High/XHigh)`（跨家族盲算另开冷窗）。*(单方案红队审计：R0 同上，2–3 席 `red-team` 混配 `Neon (XHigh)` + `Carbon (High)` + 获同意时的 `Opus 5.5 (High)`。)*
