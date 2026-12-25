# Antigravity 宿主模型 × 思考档位速查（Council 配席 & Swarm/特种兵分档）

> **快照日期**：`2026-12`｜**使用铁律**：仅供 Kratos 主理人调度查阅，**严禁注入辩论席、`/swarm` 写手或特种兵 prompt**；始终以当次宿主实查可用列表为准，表外新模型/新档位直接向用户摊牌，严禁臆造。

## 1. 全宿主模型 × 思考档位边界（保留故障机理，去跑分水分）

| 模型（额度） | 可用档位 | 甜点与强项 | 核心雷区与故障机理 | Kratos 适配角色 |
| :--- | :--- | :--- | :--- | :--- |
| **Gemini Neon**（共享 Gemini） | `Low`/`Medium`/`High`(默认)/`XHigh` | `High` 性价比高且快；`XHigh` 旗舰代码与推理、最低编造率；长上下文缓存保活强（空闲 `10m` 内稳在 `85%–91%`） | `Low` 能力断崖下跌；`XHigh` 耗时重且 200K+ 叠加上下文烧额快 | **`/swarm` Coordinator（首选 `High`）**、核心写手、`toolsmith`、终局 6 轴审、议会 `red-team` & 仓内 R0（`Med/High`） |
| **Gemini Carbon**（共享 Gemini） | `Low`/`Medium`(默认)/`High`（无 XHigh） | `Medium` 闭卷幻觉全场最低（`4.2%`）；`High` 安全/CWE 旗舰 | 全场最慢（高 TTFT）；**`Low`（19.8%）与 `High`（11.4%）幻觉反升**；仓内只读 R0 跑 `Medium` 偏慢贵 | **外源/文献 `librarian` 与高风险外源 R0 首选 `Medium`**；高危安全/并发终局冷审或议会 `red-team` 选 `High` |
| **Gemini Helium**（全计划） | `Low`/`Medium`/`High`(默认)/`XHigh` | 极快、长上下文检索准、少复读文件；`XHigh` 胜任复杂重构与短命 `skeleton` | `Low`/`Medium` 陡降；**闭卷幻觉 ~18%**；**缓存短寿实测红线：空闲 `2–3m` 过半驱逐，`>=4m` 82%–88% 归零** | **`recon`、常规 `/swarm` 正交写手与单波 `integrator` 首选 `High`**；复杂重构/`skeleton`/议会 `pragmatic` 选 `XHigh`；**禁做长等待 Coordinator，跨 `>4m` 空闲禁复用** |
| ~~**Gemini Hydrogen**~~ *(停用)* | - | - | 已由 Helium 替代 | **禁派议会席位与新开 `/swarm` 写手** |
| **Claude Opus 5.5**（独立伙伴额度） | `Low`/`Medium`(默认)/`High` | 开放破题、多模态与跨家族异构视角极强 | 独立额度**耗尽不自动回退 Gemini**；闭卷积极猜答（低非幻觉率） | **日常特种兵默认禁用**；仅议会跨家族 `ambitious`（`High`）或用户显式点名启用 |
| **Claude Sonnet 5.5**（独立伙伴额度） | `Low`/`Medium`(默认)/`High` | `High` 清晰边界编码/前端重构强且快 | `Medium` 能力陡降；独立额度无回退 | **日常特种兵默认禁用**；仅议会或 `/swarm` 经用户确认启用（`High`） |
| **Orchestrator (Neon/Carbon)** | 固定组合 | 单会话规划+执行自动交接 | 内部自动切模型破坏单席纯粹性；**每 30 步强制切 Plan Mode 打断 `/swarm` 并击穿跨模型缓存** | 仅适合人类单会话直选；**禁做 `/swarm` Coordinator、议会单席或子 worker** |

## 2. 日常研发：特种兵、匿名子代理与 `/swarm` 分档策略（破除盲目 `inherit`）

- **默认边界**：日常特种兵**及一切临时匿名子代理**一律静默在 **Gemini 系列**内按角显式选档（**严禁在旗舰/`XHigh` 主会话下对 `recon`/只读查证/轻量任务盲用 `inherit`**，亦禁在轻模型主会话下对重审/攻坚盲用 `inherit`；未经用户点名绝不动 Claude）。启用 `/swarm` 须已开启或经同意，并在派工前（可并入 HITL #2）亮出 `分片/裁判 → 模型×档位` 及「独立红锁 / 低风险直出」分流表过目。*(宿主仅允许别名时按括号 `flash`/`pro` 回退。)*
  1. **`recon` / 仓内只读查证子代理**：`Gemini Helium (High)`（`flash`）——极快、少复读。
  2. **`librarian`（知识卡蒸馏）**：外源/开放文献选 `Gemini Carbon (Medium)`（最低幻觉），纯仓内实测整理求快可选 `Gemini Neon (Medium/High)`（`pro`）——**禁派 `Helium (XHigh)` 或 `Claude` 凭记忆写外部事实**。
  3. **`red-tester`（独立红灯契约测试员）**：`Gemini Neon (High)`（同分片写手达 `Neon (XHigh)` 或高危安全/并发对抗同步升 `Neon (XHigh)`，`pro`；严禁低于写手档位）；仅派高危分片。
  4. **`/swarm` 并行写手（`workspace: "share"`，`LLM-IO` 槽）**：常规正交分片 `Gemini Helium (High)`；跨文件复杂重构或短命 `skeleton` 用 `Gemini Helium (XHigh)`；核心并发/状态机硬骨头用 `Gemini Neon (High/XHigh)`。
  5. **`integrator`（`/swarm` 单轨合流构建员，`workspace: "inherit"`，独占 `CPU-Build` 槽）**：默认 `Gemini Helium (High)`（复杂跨模块回归分诊可升 `Helium (XHigh)` / `Neon (High)`）；**短间隔（`<4m`）同 Phase 波次可 `waiting` 复用，空闲预计 `>4m`、连遇 `>1` 轮 `BOUNCE` 或跨 Phase 一律换新**（防 Helium 缓存清零重算），绝不替代冷 `e2a-verifier`。
  6. **`toolsmith`**：`Gemini Neon (High/XHigh)`（`pro`）。
  7. **`e2a-verifier`（硬铁律：主裁判严禁低于本 Phase/本轨最高写手档位，含 `Review Fixes` r2+ 复验禁降档放水）**：
     - **中间 Phase 常规冷验**：写手最高 `Helium` 配 `Gemini Helium (XHigh)` 或 `Neon (High)`；写手达 `Neon (High)` 配 `Neon (High/XHigh)`；写手达 `Neon (XHigh)` 配 `Neon (XHigh)`（`pro`）。
     - **Final Phase 全轨 6 轴终局冷审**：**`Gemini Neon (High/XHigh)`**（最高写手为 `Neon XHigh` 时主裁判须配 `Neon XHigh`；高危安全/并发可加配或直选 **`Gemini Carbon (High)`**，上限同前；`pro`）。
  8. **`playtester`（零源码黑盒试吃员）**：**`Gemini Neon (High)`**（复杂 UI 可升 `XHigh`，`pro`）；禁派 `Helium Low/Med` 防看图脑补。
  9. **`monitor`（可选看门狗）**：仅无人值守长跑且有余量时选 **`Gemini Helium (High)`**（缺额默认不挂）。

## 3. `kratos-council` 开席配席速查（开席前须亮表确认；别名受限时括号回退并明示）

- **情景 A｜`/swarm` 可用且用户明确确认启用 Claude 独立额度**
  - `fact-checker`（R0）：仓内源码/Git 实证默认 **`Gemini Neon (Medium/High)`**（求极速扫仓可选 `Gemini Helium (High)`）；仅外源文献/高幻觉风险基线点名选 `Gemini Carbon (Medium)`（勿选 `High`）
  - `solver-pragmatic`：`Gemini Helium (XHigh)`（或前端/清晰边界选 `Claude Sonnet 5.5 (High)`）
  - `solver-ambitious`：`Claude Opus 5.5 (High)`
  - `red-team`：`Gemini Neon (XHigh)`（安全/协议向可换 `Gemini Carbon (High)`）
- **情景 B｜仅用 Gemini 系列（默认直开安全默认；未点名 Claude、缺额或退回 `invoke_subagent` 一律选此）**
  - `fact-checker`（R0）：仓内实证默认 **`Gemini Neon (Medium/High)`**（`pro`；极速扫仓可选 `Gemini Helium (High)` / `flash`；仅外源高幻觉基线选 `Gemini Carbon (Medium)`）
  - `solver-pragmatic`：`Gemini Helium (XHigh)`（`pro`）
  - `solver-ambitious`：`Gemini Neon (High/XHigh)`（`pro`，错开模型可换 `Gemini Carbon (High)`）
  - `red-team`：`Gemini Neon (XHigh)` 或 `Gemini Carbon (High)`（`pro`）
- **追问防火墙（`q-<topic>` / `q-blind`，禁进 `/swarm` 看板，一次性隔离 `invoke_subagent`）**：一律配 `Gemini Neon (High/XHigh)`（受限时 `pro` 并明示；跨家族独立盲算提示另开冷窗）。*(单方案红队审计：R0 同上，2–3 席 `red-team` 混配 `Neon (XHigh)` + `Carbon (High)` + 获同意时的 `Opus 5.5 (High)`。)*
