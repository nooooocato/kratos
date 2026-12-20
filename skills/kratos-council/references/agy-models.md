# Antigravity 宿主模型 × 思考档位速查（Council 配席参考）

> **快照日期**：`2026-12`（依据 Antigravity 官方 `models.md` / `effort.md` 与 Artificial Analysis v5.1、Vals AI、LMArena 公开榜单整理）。  
> **使用铁律**：仅供 `kratos-council` 主持人配席查阅，**严禁注入辩论席或 `q-*` 子代理**；始终以当次宿主实查可用列表为准，遇到本表未收录的新模型/新档位直接向用户摊牌，严禁臆造。

## 1. 全宿主模型 × 思考档位对比

*(价格为公开 API 参考单价/1M 输入·输出，仅作成本与耗时量级参考；未公开的单个中间档不推测。)*

| 模型（参考价 · 额度） | 可用思考档位 | 甜点档与实测强项 | 踩坑档与主要雷区 | 议会适配席位 |
| :--- | :--- | :--- | :--- | :--- |
| **Gemini Neon** (`$3/$15` · 共享 Gemini) | `Low` / `Medium`(默认) / `High` / `XHigh`(Extra) | `High` 吃 ~98% 峰值（~126 tok/s）；`XHigh` AA v5.1 **59**（Gemini 最高）、Coding Agent **58.6 (#1)**、Vals **~69.8%**、Agent Arena 1342 (#4) | `Low` 断崖下跌（TB 4.0 仅 32.8%）；`XHigh` 耗时较重（~20m） | `red-team`（`High/XHigh`）；缺 Claude 时兼 `solver-ambitious` |
| **Gemini Carbon** (`$4/$20` · 共享 Gemini) | `Low` / `Medium`(默认) / `High`（无 XHigh） | `High` AA v5.1 **55**、**Text Arena #1**、**SEC/CWE 安全旗舰**、TB 4.1 峰值 ~65.8%、低幻觉 | 全场最慢最贵（~81–87 tok/s，TTFT >60s，~30m/test）；`Low` 又贵又弱 | 备选 `red-team`（安全/协议/低幻觉向）；**默认勿放 R0 拖慢全席**（极复杂老仓/高危安全审计不介意慢时可用 `High`） |
| **Gemini Helium** (`$1.5/$7.5` · 全计划可用) | `Low` / `Medium` / `High`(默认) / `XHigh`(Extra) | `High` AA **50**、极快（~4–9m）、**GraphWalks 长上下文 F1 86.8%**；`XHigh` AA **55**（追平 Carbon High），输出克制（比 Hydrogen 少 >40%） | `Low` (~25) / `Medium` (~40) 降幅陡峭 | **`fact-checker` 首选（`High`）**；**`solver-pragmatic` 首选（`XHigh`）** |
| **Gemini Hydrogen** (`$1.5/$7.5` · 全计划可用) | `Low` / `Medium` / `High`(默认) / `XHigh`(Extra) | `High` Vals Index 67.3%（胜 Helium），擅磨脏活/长迁移 | 长上下文结构弱（GraphWalks 58.5%）；`XHigh` 极冗长（160k+ tok），天花板低于 Neon/Carbon | 非优选辩论席；**严禁拿来冒充 Opus 5.5 替代** |
| **Claude Opus 5.5** (`$4/$20` · 独立伙伴额度) | `Low` / `Medium`(默认) / `High` / `Max` *(API 含 `xhigh`)* | `Max` AA v5.1 **55–58**、**Agent Arena #3 (1378)**、Vals ~69.7%（SWE Multimodal #1 70.2%、TB 4.1 65.8%、Legal 72.4%）；开放权衡与异构视角极强 | 独立配额**耗尽不自动回退 Gemini**（BYOK Gemini Key / Pro 试用期不可用）；`High` Agent Arena 降至 #8 (1286)；`Max` 极烧额度（~`$11.4`/task） | **有额度时 `solver-ambitious` 首选（`High/Max`）**；或跨家族 `red-team` |
| **Claude Sonnet 5.5** (`$2/$10` · 独立伙伴额度) | `Low` / `Medium`(默认) / `High` / `Max` *(API 含 `xhigh`)* | `Medium`–`High` 清晰边界编码/重构强；**Vibe Code ~92.4%**、TB 4.0 **~70.6%**、速度比上代快 30%+ | `Medium` AA 仅 ~41；**`Max` 严重冗长陷阱（193k–347k tok，~39m，~`$7.6–$12.3`/task，反不如 Opus 5.5 Med/High）**；独立额度无自动回退 | 有额度时可选作 `solver-pragmatic`（`High`）；**避开 `Max`** |
| **Orchestrator (Neon/Carbon)** | 固定组合（`/effort` 不可调） | 日常单人开发的规划+执行自动交接 | 内部自动切模型，破坏单席纯粹性与盲评边界 | **禁派单辩论席** |

## 2. 开席推荐配席（按实查可用情况二选一）

- **情景 A｜Claude 额度可用（最优跨家族组合）**
  - `fact-checker`：`Gemini Helium (High)`
  - `solver-pragmatic`：`Gemini Helium (XHigh)`（或偏向清晰边界实现/前端时选 `Claude Sonnet 5.5 (High)`，禁 `Max`）
  - `solver-ambitious`：`Claude Opus 5.5 (High)`（硬架构大决策可升 `Max`）
  - `red-team`：`Gemini Neon (XHigh)`（安全/协议向可换 `Gemini Carbon (High)`）
  - `q-blind`：`Gemini Neon (High/XHigh)` 或 `Claude Opus 5.5 (High)`
- **情景 B｜Claude 缺额 / 仅 Gemini 可用（单家族最优组合）**
  - `fact-checker`：`Gemini Helium (High)`（备选 `Gemini Neon (Medium)`）
  - `solver-pragmatic`：`Gemini Helium (XHigh)`
  - `solver-ambitious`：`Gemini Neon (High/XHigh)`（想错开模型可换 `Gemini Carbon (High)`）
  - `red-team`：`Gemini Neon (XHigh)`（或 `Gemini Carbon (High)`）
  - `q-blind`：`Gemini Neon (High/XHigh)`
  - *(单方案多角度红队审计：`fact-checker` 用 `Helium (High)`，2–3 席 `red-team` 混配 `Neon (XHigh)` + `Carbon (High)` + 有额度时的 `Opus 5.5 (High/Max)`；若加下游轻执行视角用 `Helium (High)`。)*

## 3. 配席三条高频防踩坑
1. **防低档悬崖**：旗舰开 `Low` 不如工程模型开 `High/XHigh`（`Neon Low < Helium High`；`Carbon Low` 又贵又弱；`Sonnet 5.5 Med` 偏低），R1/红队/盲算绝不配 `Low`。
2. **防小模型满档反噬**：`Sonnet 5.5 (Max)` 与 `Hydrogen (XHigh)` 会触发极度冗长与耗时爆炸，性价比与稳定性反不如旗舰 `High`。
3. **防伪跨家族凑数**：Claude 缺额时如实告知用户并按情景 B 复用 Gemini 旗舰高/顶档，**绝不拿 `Hydrogen` 降档冒充异构席位**。
