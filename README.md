# Kratos 使用指南（人类视角 & Master Agent 总控视角）

> **核心哲学**：硬铁轨靠外部裁判锁死，软品味靠说人话对齐；仓内极薄微内核可裸机迁移，仓外特种兵按需编排。

---

## 一、你（人类）该怎么用 Kratos

你**不需要盯着每一步**，也不用背复杂流程——只需按当下状态挑对应入口，在 **4 个高杠杆卡点（HITL #1–#4）** 做取舍拍板即可。

### 1. 什么场景说什么话（日常口令速查）

| 你现在的念头 | 怎么触发 | 会发生什么 / 你需要做什么 |
| :--- | :--- | :--- |
| 刚接手新/老项目，想立规矩 | `/kratos-setup` 或“用 Kratos 初始化项目” | 模型先只读扫代码与旧文档冲突 → **HITL #1**：你拍板现状 `product.md`（含 5–10 条人话品味）、远期 `product-ambitions.md`（禁抢跑）、模块边界与 `L0–L4` 真实命令。 |
| 改 1–2 个文件的小 Bug / 小调整 | **直接说需求**（不用点任何技能） | 自动走 **Tiny Bypass**：直接改码、跑窄测试、提交，不开 Track。 |
| 我自己都拿不准要什么 / A 和 B 在打架 / 想先摸性能或视觉上限 | `/kratos-spike` 或“先做个 Spike 探探 XXX” | **绝不建正式轨、绝不改主干抽象**。先锁 1 个核心问题 + 最小观测裁判（先造温度计），在 `.work/spikes/` 试出真数据/画面，交 1 页权衡报告给你拍板；实验代码丢弃，实证结论沉淀进 `knowledge/`。 |
| 需求清楚，准备干一个大功能或大重构 | `/kratos-track` 或“开个新 Track 做 XXX” | 先自动跑 `drift_radar.py` 绕圈体检；Deep 轨并行派只读 `Recon` 摸底 + `Librarian` 查文献沉淀知识卡 → **HITL #2**：挑明互斥矛盾，请你签清 **必保清单 + 放弃清单** → 落盘 `spec.md`（含起始锚点）与 `plan.md`。 |
| 规划好了，开始写代码（可换轻量快模型 Rush） | `/kratos-work` 或“继续推进当前 Track” | 自治跑 TDD（带断言锁，严禁偷改测试）、卡壳 2 轮自动唤 `Toolsmith` 造探针、绿灯后自动做 `Shape & Fine` 减法精修；中间 Phase 走冷 `E2A` 自动放行，**不打扰你**。 |
| 专攻延迟 / 帧率 / 内存 / 寄存器 / 包体等量化指标 | `/kratos-hillclimb` 或“用爬山压低 XXX” | 冻结快裁判 + 仓外 TSV 双基线噪底 + 反 Goodhart 反指标 + 一次只改 1 变量、没过噪底立刻 `git checkout` 回滚；3 连败自动停下找你升维。 |
| 重大不可逆架构分叉或长周期稳态红队审计 | `/kratos-council` 或“开议会辩/白板红队审一下 XXX” | *(仅你显式点名才开)* 仓库绝对只读，架构分叉拉全脑三席盲评 + 强制放弃清单；单一设计审计派多角度盲审红队（含 6 个月/10× 规模熵增推演）；拍板后回流 Track。 |
| 最后一个 Phase 做完，准备验收归档、导出通用 Skill 或回滚 | `/kratos-review`（或 Final Phase 自动切入） | 冷上下文 `E2A` + 6 轴实证审查（含并发/资源/安全与 `L4`）+ 顶置 3 行防呆摘要 → **唯一一次 HITL #4 签字** → 自动覆写 `product` 现状、Touch-on-Use 沉淀 `knowledge/`/`guides/`、Code-Eats-Prose `ACTIVE <= 15` 代谢、`tracks.md` 热冷分离移入 `archive/index.md`，并可同轮将通用工具/SOP 毕业吐出为独立可迁移 Skill。 |

### 2. 人类用得最爽的 4 个习惯
1. **遇到 `Drain` 切点就果断清屏开新会话**：Deep Track 落盘 `spec.md` 后、或某个 Phase 结束提示上下文变重时，直接新开一个干净会话（甚至切更便宜更快的模型）喊 `/kratos-work`——靠 `spec.md` 起始锚点 + 3 行交接快照 + `knowledge/` 短卡直接满血开工，不背前面吵架和摸底的废料；新会话开工首句还会自动给你 **2 行记忆回显**防隔天失忆。
2. **拍板前先扫顶置 3 行人话 Double-Check**：每次方案定稿、终局签字、绕圈转向或回滚前，顶部 3 行会把“变什么 / 放弃或删什么 / 最大隐藏假设或不可逆风险”直接摊在第一屏，10 秒扫完防盲签返工。
3. **撞上绕圈急刹（HITL #3）时，别催模型“再试试方案 4”**：一旦 `drift_radar` 报短命决策、救火风暴或旧否决回摆，立刻停手做二选一——**写放弃清单砍需求**，或者**退回 `/kratos-spike` 先造观测裁判**。
4. **只审图纸、只签放弃清单、只盯终局验收**：把中间怎么写测试、怎么调工具、怎么过中间 Phase 的自治空间彻底还给模型。

### 3. 人类操作全景流程图

```mermaid
flowchart TD
    H_START(["你有了一个想法或需求"]) --> H_TYPE{"什么性质的活?"}

    H_TYPE -- "首次接入项目" --> H_SETUP["触发 kratos-setup"]
    H_SETUP --> H_HITL1{{"HITL #1 拍板: 现状与品味 vs 远期野心 / 模块边界 / 验证命令"}}
    H_HITL1 --> H_READY(["仓库微内核就绪"])

    H_TYPE -- "1-2 文件小修" --> H_TINY["直接提需求 (Tiny Bypass: 免建轨直改直测)"]
    H_TINY --> H_DONE(["完成交付"])

    H_TYPE -- "没想清 / 诉求打架 / 未知上限" --> H_SPIKE["触发 kratos-spike (先造温度计再实验)"]
    H_SPIKE --> H_SPIKE_CALL{{"看 1 页实证结论: 勾出必保项与放弃项"}}
    H_SPIKE_CALL -- "方向明了, 准备施工" --> H_TRACK
    H_SPIKE_CALL -- "证伪止损" --> H_DONE

    H_TYPE -- "清晰大功能 / 重构" --> H_TRACK["触发 kratos-track (自动绕圈体检 + 摸底)"]
    H_TRACK --> H_RADAR{"是否触发 Git 绕圈急刹?"}
    H_RADAR -- "是 (HITL #3)" --> H_BRAKE{{"急刹三选一: 签放弃清单砍需求 / 转 Spike 造裁判 / 交新证伪数据"}}
    H_BRAKE -- "转探索" --> H_SPIKE
    H_BRAKE -- "放行" --> H_HITL2
    H_RADAR -- "无异常" --> H_HITL2{{"HITL #2 拆矛盾: 签必保+放弃清单, 确认 spec 与 plan"}}

    H_HITL2 -- "重大架构分叉 (你显式点名)" --> H_COUNCIL["触发 kratos-council 跨模型盲评 → 拍板回流"]
    H_COUNCIL --> H_HITL2
    H_HITL2 -- "定稿落盘 (Deep轨推荐此处清屏换窗)" --> H_WORK["触发 kratos-work (可切轻量快模型 Rush)"]

    H_WORK --> H_MID{"盘中是否撞墙 / 3连败 / 前提证伪?"}
    H_MID -- "是 (HITL #3)" --> H_BRAKE
    H_MID -- "否 (中间 Phase 自动过关不打扰)" --> H_FINAL["Final Phase 自动进 kratos-review"]
    H_FINAL --> H_HITL4{{"唯一一次 HITL #4 终局签字: 放行归档 / 补修 / 逻辑回滚"}}
    H_HITL4 -- "放行" --> H_DISTILL["自动反向提纯: 更新现状与品味 + 知识入库 + ACTIVE代谢"]
    H_DISTILL --> H_DONE
```

---

## 二、Master Agent（总控主理人）该怎么用 Kratos

Master Agent 无需单独装第 8 个厚重技能——只要插件启用，[rules/kratos_adapter.md](rules/kratos_adapter.md) 会自动挂入运行期上下文，充当总控路由脑。

### 1. 启动与上下文铁律（L0 → L1 → L2）
1. **L0 必读（极轻）**：`AGENTS.md` → `kratos/PROTOCOL.md` → 扫三张索引（`tracks.md`、`decisions/ACTIVE.md` 标签、`knowledge/index.md` 标签）。
2. **L1 懒加载**：只点开当前活跃轨的 `spec.md` / `plan.md`（优先从起始锚点与上阶段 3 行快照切入）、命中的单条决策与 1–2 张知识卡、`product.md`、`tech-stack.md`。`product-ambitions.md` **只在规划与决策时瞄一眼防焊死未来，执行期严禁抢跑**。
3. **L2 隔离**：日常开发严禁读 `kratos/archive/` 与 `kratos/decisions/archive/`（仅 `drift_radar` 或排查旧否决回摆时扫描）。

### 2. 五张特种兵卡与 `/swarm` 并行编排纪律

| 角色卡（`<plugin_dir>/references/specialists/`） | 宿主能力要求 | 铁律边界 | 受限宿主降级 |
| :--- | :--- | :--- | :--- |
| **`recon.md`**（前置刮研） | 只读代理（`research` / 只读 worker） | 除 `.work/recon.md` 外严禁改任何文件；不给方案建议 | 主理人只读扫完直接落盘 `.work/recon.md` |
| **`librarian.md`**（知识蒸馏） | 可写代理（`self` / 高事实力 worker） | 仅写 `kratos/knowledge/`；单卡 `<=80` 行标 `[Verified]/[External]`；仅回传路径/标签/等级 | 主理人代写或由只读代理返回正文后主线落盘 |
| **`toolsmith.md`**（摩擦工具匠） | 可写+可执行代理（`self` / worker，**禁只读**） | 优先在仓根 `.work/tools/` 造探针自测；严禁改业务码；退场保留脚本 | 主理人隔离在 `.work/tools/` 造并自测探针，不改业务码 |
| **`e2a-verifier.md`**（冷上下文验真） | 可执行代理（运行时门禁**禁只读**） | **严禁改任何代码/测试/spec/plan**；只看冷 `diff`；守 5 不变量；报 `Pass`/`Fail`/`Blocked` | 主理人做无自我辩解的冷 diff 实跑核验，严禁静默降级 |
| **`council-rules.md`**（议会注入卡） | 原样注入全部议会席位与追问子代理 | 仓库只读禁重构建、超时 `<=15s/45s`、帖长 `<=30L`、R1 禁读板、`q-<topic>`/`q-blind` 隔离 | 仓外分文件盲写回退，仍守只读与限时边界 |

- **并行铁律**：
  - 规划期（Deep Track）：`recon` 与 `librarian` 可同轮并行派发。
  - 执行期（`kratos-work`）：同一 Phase 内**文件/模块边界完全正交**的 Milestone，可用 `/swarm`（写手用 `workspace: "share"`，死守**一文件一写手**）或并行 subagent 推进；**并行写手严禁改 `plan.md`**，合入验绿后由主 Worker 统一勾 `[x]` 提交。有共享状态或隐性耦合的 Milestone 坚决串行。
- **裸机无缝接手**：即使把仓库交到未装 Kratos 插件的裸 Agent 手里，对方只读根目录 `AGENTS.md` → `kratos/PROTOCOL.md` 即可沿用完全相同的账本、漏斗、断言锁、3 行快照与代谢规则。

### 3. Master Agent 总控编排流程图

```mermaid
flowchart TD
    M_START(["Master Agent 启动 / 接手新任务"]) --> M_CHECK{"仓库有 kratos/PROTOCOL.md?"}
    M_CHECK -- "无" --> M_SETUP["kratos-setup: 扫冲突 / 1批3问 → HITL #1 → 落盘微内核并验 L0"]
    M_SETUP --> M_L0
    M_CHECK -- "有" --> M_L0["L0 加载: PROTOCOL + tracks + ACTIVE标签 + knowledge/index标签"]

    M_L0 --> M_ROUTE{"对照 kratos_adapter.md 态势表路由"}
    M_ROUTE -- "1-2文件局部小修" --> M_TINY["Tiny Bypass: 直接改码 + 窄测试 + 提交 (连续救火顺跑雷达)"]
    M_ROUTE -- "目标模糊 / 诉求互斥" --> M_SPIKE["kratos-spike: 1问题 + 最小裁判 → .work/spikes/ 实验 → 切主分支沉淀 knowledge 与 REJECTED- → 删分支"]
    M_ROUTE -- "纯数值/性能调优" --> M_HC["kratos-hillclimb: 冻结裁判+反指标 → 仓外TSV双基线 → 单变量 Keep/Revert → 先 commit 再挂 git notes"]
    M_ROUTE -- "用户显式点名议会" --> M_COUNCIL["kratos-council (仓库只读): R0 fact-checker(含雷达) → R1 盲评/多角度红队(含长周期算术) → 红队原声+按需Mixin → 拍板写 ACTIVE/REJECTED- → 回流 Track"]
    M_ROUTE -- "明确大任务 / 重构" --> M_TRACK_RADAR["kratos-track: 跑 drift_radar.py (零词表统计 + [Stale?] + 否决表 + 已结案 --since-sha)"]
    M_ROUTE -- "续推活跃 Track" --> M_WORK

    M_TRACK_RADAR --> M_ALARM{"命中 STAT_OUTLIER / 语义回摆?"}
    M_ALARM -- "是" --> M_HITL3{{"HITL #3 急刹: 甩出 Git 证据 → 签放弃清单 / 转 Spike / 交新数据 + 记结案 SHA"}}
    M_HITL3 -- "转探索" --> M_SPIKE
    M_HITL3 -- "放行" --> M_DEPTH
    M_ALARM -- "CLEAN" --> M_DEPTH{"Fast 还是 Deep Track?"}

    M_DEPTH -- "Deep" --> M_PARALLEL_PREP["并行派 Sub: recon (.work/recon.md) + 按需 librarian (knowledge/)"]
    M_PARALLEL_PREP --> M_HITL2
    M_DEPTH -- "Fast" --> M_HITL2{{"HITL #2 拆弹: 唯一解直出; 真分叉并列2路禁单模型硬缝; 签必保+放弃清单"}}

    M_HITL2 --> M_INIT["落盘 spec.md (含非排他起始锚点+禁改区) + plan.md + 按需入 ACTIVE/REJECTED- → Drain 清屏切点"]
    M_INIT --> M_WORK["kratos-work: 按起始锚点 + 3行快照 + 命中知识卡冷启"]

    M_WORK --> M_EXEC_MODE{"同 Phase Milestone 文件边界正交?"}
    M_EXEC_MODE -- "是" --> M_SWARM["/swarm (share 一文件一写手, 分片不改 plan.md) → 主 Worker 合入验绿统一勾完成"]
    M_EXEC_MODE -- "否" --> M_SERIAL["单线 TDD (断言锁) / 轨内 hillclimb"]
    M_SWARM --> M_FRICTION
    M_SERIAL --> M_FRICTION{"盲改 / 2-Fix 未收敛?"}

    M_FRICTION -- "是" --> M_SMITH["派可执行 Sub: toolsmith (.work/tools/ 造探针自测, 禁改业务码)"]
    M_SMITH --> M_PREMISE{"证伪 spec 或撞救火阈值?"}
    M_PREMISE -- "是" --> M_HITL3
    M_PREMISE -- "否" --> M_SERIAL
    M_FRICTION -- "测试全绿" --> M_FINE["Shape & Fine: 对照 product.md 减法精修 + Zero Bonsai → 单次原子提交"]

    M_FINE --> M_PHASE{"Phase 全部完成?"}
    M_PHASE -- "否" --> M_EXEC_MODE
    M_PHASE -- "是" --> M_FINAL{"Final Phase?"}

    M_FINAL -- "否 (中间 Phase)" --> M_E2A["派冷上下文可执行 Sub: e2a-verifier (禁改码, 5不变量, 报 Pass/Fail/Blocked)"]
    M_E2A -- "Fail (上限2轮修)" --> M_SERIAL
    M_E2A -- "Pass" --> M_SNAP["取已验代码 HEAD SHA 记 checkpoint + 写 3 行交接快照 → 提交 plan.md (默认直推, 偏重才提示清屏)"]
    M_SNAP --> M_EXEC_MODE

    M_FINAL -- "是 (直交 Review)" --> M_REVIEW["kratos-review: 热会话先派冷 e2a-verifier + 6轴实证审查 (含并发/资源/安全+L4+SOP) + 顶置3行Double-Check"]
    M_REVIEW --> M_HITL4{{"唯一一次 HITL #4 终局签字: 归档(含可选毕业导出Skill) / 修复 / 仅审 / 逻辑回滚"}}
    M_HITL4 -- "应用修复" --> M_FIX["Review Fixes: 原子补丁+回归测试 → 复跑门禁+冷 e2a-verifier"]
    M_FIX --> M_HITL4
    M_HITL4 -- "放行归档" --> M_DISTILL["4步提纯: 覆写product现状 → Touch-on-Use沉淀+仓外毕业Skill → Code-Eats-Prose代谢 → 移出tracks.md入archive/index"]
    M_DISTILL --> M_END(["账本洁净, 交付收官"])
    M_TINY --> M_END
```

---

## 三、安装与导出
将本 `kratos/` 目录整体复制到：
- **全局生效（Antigravity）**：`~/.gemini/config/plugins/kratos/`（Windows 为 `%USERPROFILE%\.gemini\config\plugins\kratos\`）
- **单项目隔离**：`<repo>/.agents/plugins/kratos/`
- 首次接入任意项目时，直接对 Agent 说 `/kratos-setup` 即可。
