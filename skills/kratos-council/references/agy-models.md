# Antigravity 宿主模型 × 思考档位速查（Council 配席参考）

> **快照日期**：`2026-12`（依据 Antigravity 官方 `models.md` / `effort.md` / 模型发布博客与 Artificial Analysis v5.1 & Omniscience v1.1、Vals AI、LMArena 公开数据整理）。  
> **使用铁律**：仅供 `kratos-council` 主持人配席查阅，**严禁注入辩论席或 `q-*` 子代理**；始终以当次宿主实查可用列表为准，遇到本表未收录的新模型/新档位直接向用户摊牌，严禁臆造。

## 1. 全宿主模型 × 思考档位对比

*(AA 分数统一采用 **v5.1** 口径，较旧版 v5.0 整体下移约 3 分；价格为公开 API 单价/1M 输入·输出。)*

| 模型（参考价 · 额度） | 可用思考档位 | 甜点档与实测强项 | 踩坑档与主要雷区 | 议会适配席位 |
| :--- | :--- | :--- | :--- | :--- |
| **Gemini Neon** (`$3/$15` · 共享 Gemini) | `Low` / `Medium`(UI默认) / `High` / `XHigh`(Extra) | `High` AA **57**（比 Carbon 省 ~32%/task，~126 tok/s）；`XHigh` AA **59**（Gemini 最高）、Coding Agent **58.6 (#1)**、Vals **~69.8%**、Omniscience 非幻觉率 **~86%**（AGY 内测最低编造率） | `Low` 断崖下跌（v5.0 ~44，TB 4.0 仅 32.8%）；`XHigh` 耗时较重（~20m） | `red-team`（`High/XHigh`）；缺 Claude 时兼 `solver-ambitious`；均衡快准 `fact-checker`（`Medium/High`） |
| **Gemini Carbon** (`$4/$20` · 共享 Gemini) | `Low` / `Medium`(默认) / `High`（无 XHigh） | **`Medium` AA 53 且 Omniscience 幻觉率全场最低 4.2%**（WANDR 实证调研 #1、CursorBench #1）；`High` AA **55**、**Text Arena #1**、**SEC/CWE 安全旗舰**、TB 4.1 ~65.8% | 全场最慢（~81–87 tok/s，TTFT >60s，`Med` ~22–24m / `High` ~25–35m）；**`Low` 幻觉率反常飙至 19.8%**；**`High` 幻觉率反升至 11.4%**（更敢硬答难题） | **零脑补严苛 `fact-checker` 用 `Medium`**（接受较慢）；安全/架构 `red-team` 用 `High` |
| **Gemini Helium** (`$1.5/$7.5` · 全计划可用) | `Low` / `Medium` / `High`(默认) / `XHigh`(Extra) | Hydrogen 继任者：`High` AA **50**、极快（~4–9m）、少复读文件 54%、**GraphWalks 长上下文 F1 86.8%**；`XHigh` AA **55**（SWE-sweep 18.9%），输出比 Hydrogen 少 >40% 且快 2× | `Low` (~25) / `Medium` (~40) 陡降；无工具凭记忆时比 Carbon 更易自信猜测（`XHigh` Omniscience 幻觉率升至 ~18%） | **高速工具查证 `fact-checker`（`High`）**；**`solver-pragmatic` 首选（`XHigh`）** |
| **Gemini Hydrogen** (`$1.5/$7.5` · 全计划可用) | `Low` / `Medium`(默认) / `High` / `XHigh`(Extra) | `High` AA 47（v5.0 为 51）、Vals Index 67.3%（胜 Helium），擅磨常规迁移与脏活 | 长上下文结构弱（GraphWalks 58.5%）；`XHigh` AA 50 但极冗长（160k+ tok），综合已被 Helium 接替 | 非优选辩论席；**严禁拿来冒充 Opus 5.5 替代** |
| **Claude Opus 5.5** (`$4/$20` · 独立伙伴额度) | `Low` / `Medium`(默认) / `High` / `Max` *(API 含 `xhigh`)* | `Max` AA **55**（v5.0 为 58）、**Agent Arena #3 (1378)**、Vals ~69.7%（SWE Multimodal #1 70.2%、TB 4.1 65.8%、Legal 72.4%）；开放破题与跨家族异构视角极强 | 独立额度**耗尽不自动回退 Gemini**（BYOK / Pro 试用不可用）；倾向积极作答而非拒答（Omniscience 非幻觉率仅 ~35%，不宜做 R0）；`High` Agent Arena 降至 #8 (1286)；`Max` 极烧额度（~`$11.4`/task） | **有额度时 `solver-ambitious` 首选（`High/Max`）**；或跨家族 `red-team`（须配代码/脚本实证） |
| **Claude Sonnet 5.5** (`$2/$10` · 独立伙伴额度) | `Low` / `Medium`(默认) / `High` / `Max` *(API 含 `xhigh`)* | `Medium`–`High` 清晰边界编码/重构强；**Vibe Code ~92.4%**、TB 4.0 **~70.6%**、速度比上代快 30%+ | `Medium` AA 仅 ~41；**`Max`（AA ~52–53，v5.0 为 56）严重冗长陷阱（193k–347k tok，~39m，~`$7.6–$12.3`/task，反不如 Opus 5.5 Med/High）**；独立额度无回退 | 有额度时可选作 `solver-pragmatic`（`High`）；**避开 `Max`** |
| **Orchestrator (Neon/Carbon)** | 固定组合（`/effort` 不可调） | 日常单人开发的规划+执行自动交接（TB 4.1 近 Carbon 成功率且省 24% 额度） | 内部自动切模型，破坏单席纯粹性与盲评边界 | **禁派单辩论席** |

## 2. 开席推荐配席（按实查可用情况与速度/严苛度取舍）

- **情景 A｜Claude 额度可用（最优跨家族组合）**
  - `fact-checker`：求快选 `Gemini Helium (High)`（靠工具回读兜底）；**求零脑补严苛基线选 `Gemini Carbon (Medium)`**（4.2% 最低幻觉，勿选 `High`）；折中快准选 `Gemini Neon (Medium/High)`
  - `solver-pragmatic`：`Gemini Helium (XHigh)`（或偏清晰边界实现/前端选 `Claude Sonnet 5.5 (High)`，禁 `Max`）
  - `solver-ambitious`：`Claude Opus 5.5 (High)`（重架构决策可升 `Max`）
  - `red-team`：`Gemini Neon (XHigh)`（安全/协议向可换 `Gemini Carbon (High)`）
  - `q-blind`：`Gemini Neon (High/XHigh)` 或 `Claude Opus 5.5 (High)`
- **情景 B｜Claude 缺额 / 仅 Gemini 可用（单家族最优组合）**
  - `fact-checker`：求快选 `Gemini Helium (High)`；求严苛低幻觉选 `Gemini Carbon (Medium)`；折中选 `Gemini Neon (Medium/High)`
  - `solver-pragmatic`：`Gemini Helium (XHigh)`
  - `solver-ambitious`：`Gemini Neon (High/XHigh)`（想错开模型可换 `Gemini Carbon (High)`）
  - `red-team`：`Gemini Neon (XHigh)`（或 `Gemini Carbon (High)`）
  - `q-blind`：`Gemini Neon (High/XHigh)`
  - *(单方案多角度红队审计：R0 按快/严选 `Helium (High)` 或 `Carbon (Medium)`，2–3 席 `red-team` 混配 `Neon (XHigh)` + `Carbon (High)` + 有额度时的 `Opus 5.5 (High/Max)`。)*

## 3. 配席三条高频防踩坑
1. **防错档反噬**：旗舰开 `Low` 既断崖又涨幻觉（`Carbon Low` 幻觉飙至 19.8%，`Neon Low < Helium High`）；而要**最低幻觉应选 `Carbon (Medium)` (4.2%) 而非 `Carbon (High)` (11.4%)**。
2. **防满档冗长与盲信**：`Sonnet 5.5 (Max)` 与 `Hydrogen (XHigh)` 冗长耗时爆炸反不如旗舰 `High`；`Helium (XHigh)` 与 `Opus 5.5` 脱离工具查证时更敢猜，涉及外部/未知事实须有源码或脚本作证。
3. **防伪跨家族凑数**：Claude 缺额时如实告知用户并按情景 B 复用 Gemini 旗舰高/顶档，**绝不拿 `Hydrogen` 降档冒充异构席位**。
