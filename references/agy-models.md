# Antigravity 宿主模型 × 思考档位速查（Council 配席 & Swarm/特种兵分档）

> **快照日期**：`2026-12`（依据 Antigravity 官方 `models.md` / `effort.md` / 发布博客与 Artificial Analysis v5.1 & Omniscience v1.1、Vals AI、LMArena 公开数据整理）。  
> **使用铁律**：仅供 Kratos 主理人调度与配席查阅，**严禁注入辩论席、`/swarm` 写手或特种兵 prompt**；始终以当次宿主实查可用列表为准，遇到本表未收录的新模型/新档位直接向用户摊牌，严禁臆造。

## 1. 全宿主模型 × 思考档位实测对比

*(AA 分数统一采用 **v5.1** 口径，较旧版 v5.0 整体下移约 3 分；价格为公开 API 单价/1M 输入·输出。)*

| 模型（参考价 · 额度） | 可用思考档位 | 甜点档与实测强项 | 踩坑档与主要雷区 | Kratos 适配角色（研发调度 / 议会） |
| :--- | :--- | :--- | :--- | :--- |
| **Gemini Neon** (`$3/$15` · 共享 Gemini) | `Low` / `Medium` / `High`(默认) / `XHigh`(Extra) | `High` AA **57**（比 Carbon 省 ~32%/task，~126 tok/s）；`XHigh` AA **59**（Gemini 最高）、Coding Agent **58.6 (#1)**、Vals **~69.8%**、Omniscience 非幻觉率 **~86%**（AGY 内测最低编造率） | `Low` 断崖下跌（不及 Helium High，TB 4.0 仅 32.8%）；`XHigh` 耗时较重（~20m） | **核心攻坚写手 / `/swarm` Coordinator / `toolsmith` / 终局 6 轴冷审**（`High/XHigh`）；快准 `librarian`/R0（`Med/High`）；议会 `red-team` & 单家族 `ambitious` |
| **Gemini Carbon** (`$4/$20` · 共享 Gemini) | `Low` / `Medium`(默认) / `High`（无 XHigh） | **`Medium` AA 53 且 Omniscience 幻觉率全场最低 4.2%**（WANDR 实证调研 #1、CursorBench #1）；`High` AA **55**、**Text Arena #1**、**SEC/CWE 安全旗舰**、TB 4.1 ~65.8% | 全场最慢（~81–87 tok/s，TTFT >60s，`Med` ~22–24m / `High` ~25–35m）；**`Low` 幻觉飙至 19.8%**；**`High` 幻觉反升至 11.4%** | **`librarian` 与零脑补 R0 首选 `Medium`**；高危安全/并发终局 6 轴冷审或议会 `red-team` 选 `High` |
| **Gemini Helium** (`$1.5/$7.5` · 全计划可用) | `Low` / `Medium` / `High`(默认) / `XHigh`(Extra) | Hydrogen 继任者：`High` AA **50**、极快（~4–9m）、少复读文件 54%、**GraphWalks 长上下文 F1 86.8%**；`XHigh` AA **55**（SWE-sweep 18.9%），输出比 Hydrogen 少 >40% 且快 2× | `Low` (~25) / `Medium` (~40) 陡降；脱离工具凭记忆时比 Carbon 更易自信猜测（`XHigh` 闭卷幻觉 ~18%） | **`recon` 与常规 `/swarm` 正交写手首选 `High`**；复杂重构/`skeleton` 写手、中间 Phase 冷验、议会 `pragmatic` 选 **`XHigh`** |
| ~~**Gemini Hydrogen**~~ (不推荐使用) | - | - | - | **禁派议会席位与新开 `/swarm` 写手** |
| **Claude Opus 5.5** (`$4/$20` · 独立伙伴额度) | `Low` / `Medium`(默认) / `High` | `Max` AA **55**（v5.0 为 58）、**Agent Arena #3 (1378)**、Vals ~69.7%（SWE Multimodal #1 70.2%、TB 4.1 65.8%）；开放破题与跨家族异构视角极强 | 独立额度**耗尽不自动回退 Gemini**（BYOK / Pro 试用不可用）；闭卷倾向积极猜答（Omniscience 非幻觉率仅 ~35%）；`High` Agent Arena 降至 #8 | **日常自治特种兵默认禁用**；仅议会跨家族（`ambitious` 首选 `High`）或用户显式点名时启用 |
| **Claude Sonnet 5.5** (`$2/$10` · 独立伙伴额度) | `Low` / `Medium`(默认) / `High` | `Medium`–`High` 清晰边界编码/重构强；**Vibe Code ~92.4%**、TB 4.0 **~70.6%**、速度比上代快 30%+ | `Medium` AA 仅 ~41；（API `Max` 有 193k–347k tok 严重冗长陷阱）；独立额度无回退 | **日常自治特种兵默认禁用**；仅议会或 `/swarm` 中经用户确认启用（选 `High`） |
| **Orchestrator (Neon/Carbon)** | 固定组合（`/effort` 不可调） | 单会话日常开发的规划+执行自动交接（TB 4.1 近 Carbon 成功率且省 24% 额度） | 内部自动切模型破坏单席纯粹性；**每 30 步强制切回 Plan Mode 会打断 `/swarm` 调度并击穿跨模型 Prompt Cache** | 仅适合人类**单会话**直选；**不建议做 `/swarm` Coordinator**（直选单模型 `Neon High`），**禁派议会单席或 `/swarm` 子 worker** |

## 2. 日常研发：特种兵与 `/swarm` 分档策略（破除盲目 `inherit`）

- **默认边界**：日常自治派发特种兵（`recon` / `librarian` / `red-tester` / `toolsmith` / `e2a-verifier` / `playtester`）**静默在 Gemini 系列内按角色选档，未经用户点名绝不调用独立额度的 Claude**；启用 `/swarm` 须当前已处于 `/swarm` 或经用户同意，并在派工前（可并入 HITL #2）亮出 `分片/裁判 → 模型×档位` 配表过目拍板（顺带标清各分片走「独立红锁」还是「低风险直出」）。*(注：若宿主 `invoke_subagent` 限制未点名时仅能传别名，按下方括号内 `flash` / `pro` 回退，严禁在轻模型主会话下对重审/攻坚盲用 `inherit`，亦禁在重模型主会话下对快扫盲用 `inherit`。)*
  1. **`recon`（前置只读刮研）**：`Gemini Helium (High)`（别名回退 `flash`）——极快、长上下文准、少复读。
  2. **`librarian`（知识卡蒸馏）**：`Gemini Carbon (Medium)`（4.2% 最低幻觉首选）或求快选 `Gemini Neon (Medium/High)`（别名回退 `pro`）——**禁派 `Helium (XHigh)` 或 `Claude` 凭记忆写外部事实**。
  3. **`red-tester`（独立红灯契约测试员）**：`Gemini Neon (High)`（同分片写手用 `Neon (XHigh)` 或高危安全/并发对抗时同步配 `Neon (XHigh)`，别名回退 `pro`；严禁低于实现写手档位）——低幻觉、边界对抗严密；仅派给高风险分片，禁派轻模型降维写契约测试。
  4. **`/swarm` 并行写手（`workspace: "share"`，`LLM-IO` 槽）**：常规正交分片用 `Gemini Helium (High)`；跨文件复杂重构或短命 `skeleton` 分片用 `Gemini Helium (XHigh)`；核心硬骨头/并发状态机分片用 `Gemini Neon (High/XHigh)`。*(按 `swarm-scheduler.md` 分槽调度，写手免跑重构建/全量验证。)*
  5. **`integrator`（`/swarm` 单轨合流构建员，`workspace: "inherit"`，独占 `CPU-Build` 槽）**：默认 `Gemini Helium (High)`（只做机械合流、单次增量编译与对照归因，别拿 `Carbon`/`Neon XHigh` 烧在跑构建读日志上；复杂跨模块冲突或回归分诊可升 `Helium (XHigh)` / `Neon (High)`）；同 Phase 跨波次默认 `waiting` 复用、跨 Phase 默认换新，**严禁替代独立冷 `e2a-verifier`**。
  6. **`toolsmith`（开发/试吃工具匠与 2-Fix 探针）**：`Gemini Neon (High/XHigh)`（别名回退 `pro`）——造操控/观测脚手架与连卡 2 轮破局。
  7. **`e2a-verifier`（分级冷验，硬铁律：主裁判档位严禁低于本 Phase/本轨最高写手档位）**：
     - **中间 Phase 常规冷验**（有 `L0`–`L3` 门禁兜底）：写手最高 `Helium` 时配 `Gemini Helium (XHigh)` 或 `Neon (High)`；写手达 `Neon (High)` 配 `Neon (High/XHigh)`；写手达 `Neon (XHigh)` 配 `Neon (XHigh)`（别名回退 `pro`）。
     - **Final Phase 全轨 6 轴终局冷审**：**`Gemini Neon (High/XHigh)`**（全轨最高写手为 `Neon XHigh` 时主裁判须配 `Neon XHigh`；高危安全/并发向可额外**加配**跨视角安全旗舰 **`Gemini Carbon (High)`**，或当全轨最高写手未超 `Neon High` 时直选 `Carbon (High)`；别名回退 `pro`）。
  8. **`playtester`（零源码黑盒多模态试吃员）**：**`Gemini Neon (High)`**（重度复杂 UI 交互可升 `XHigh`，别名回退 `pro`）——多模态识图准、极低编造率；禁派 `Helium Low/Med` 防看图脑补。
  9. **`monitor`（长跑 `/swarm` 可选看门狗，按 `swarm-scheduler.md` 启用）**：实查 `swarm(action="models")` 有余量时优先 **`Gemini Helium (High)`**（缺额默认不挂防继承旗舰烧额，除非用户同意省 `model` 回退默认）。

## 3. `kratos-council` 开席配席速查（开席前须亮表获用户确认；`invoke_subagent` 静态枚举受限时括号内 `flash`/`pro` 回退并明示）

- **情景 A｜`/swarm` 可用且用户明确确认启用 Claude 独立额度**
  - `fact-checker`：求快选 `Gemini Helium (High)`；求零脑补严苛基线选 `Gemini Carbon (Medium)`（勿选 `High`）；折中选 `Gemini Neon (Medium/High)`
  - `solver-pragmatic`：`Gemini Helium (XHigh)`（或清晰边界/前端向选 `Claude Sonnet 5.5 (High)`）
  - `solver-ambitious`：`Claude Opus 5.5 (High)`
  - `red-team`：`Gemini Neon (XHigh)`（安全/协议向可换 `Gemini Carbon (High)`）
- **情景 B｜仅用 Gemini 系列（默认直开安全默认；未点名 Claude、缺额或退回 `invoke_subagent` 时一律选此）**
  - `fact-checker`：求快选 `Gemini Helium (High)`（`flash`）；求严苛低幻觉选 `Gemini Carbon (Medium)`；折中选 `Gemini Neon (Medium/High)`（`pro`）
  - `solver-pragmatic`：`Gemini Helium (XHigh)`（`pro`）
  - `solver-ambitious`：`Gemini Neon (High/XHigh)`（`pro`，想错开模型可换 `Gemini Carbon (High)`）
  - `red-team`：`Gemini Neon (XHigh)`（`pro`，或 `Gemini Carbon (High)`）
- **追问防火墙（通用，禁进 `/swarm` 看板，强制一次性隔离 `invoke_subagent`）**：`q-<topic>` / `q-blind` 一律配 `Gemini Neon (High/XHigh)`（受限时回退 `pro` 并明示；确需跨家族独立盲算则提示用户另开冷窗）。
  - *(单方案多角度红队审计：R0 按快/严选 `Helium (High)` 或 `Carbon (Medium)`，2–3 席 `red-team` 混配 `Neon (XHigh)` + `Carbon (High)` + 用户同意时的 `Opus 5.5 (High)`。)*
