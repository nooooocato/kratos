# Kratos Repo Micro-Kernel (`PROTOCOL.md`)

> 即使未装任何外部插件，遵循本页契约即可无缝接手并保持账本洁净。

## 1. 渐进加载漏斗（L0 -> L1 -> L2）
- **L0（每次必扫）**：本文件 + `tracks.md` + `decisions/ACTIVE.md`（扫标签/标题）+ `knowledge/index.md`（扫标签/标题）。
- **L1（按需点开）**：活跃 `tracks/<id>/{spec,plan}.md`、`BACKLOG.md`（记待办/开轨/归档时读）、命中知识卡与决策、
  `product.md`、`tech-stack.md`、可选 `journeys.md` 及 `AGENTS.md` 挂接的专有 SOP（`kratos/guides/` 或 `.agents/skills/`）。
  `product-ambitions.md` 仅用于决策防焊死，**禁止当期抢跑**。
- **L2（日常不读）**：`archive/`（含 `archive/index.md`）与 `decisions/archive/`，仅排查旧否决回摆或考古时翻阅。

## 2. 三档任务分流 + 待办蓄水池
1. **Tiny Bypass**：1–2 文件局部小修或零契约机械同步（如跨文件内部重命名，不改对外 API/序列化键/运行时语义），直改、跑测、提交，免开 Track。
2. **Spike**：目标模糊、物理上限或实测未知 → 在 `.work/spikes/<slug>/` 或独立分支锁定「1 问题 + 最小裁判」，
   **严禁建正式 Track 或写 `ACTIVE.md`**；实验代码丢弃，证伪路线落档 `decisions/archive/REJECTED-<slug>.md`。
3. **Track（统一正轨）**：明确大任务、重构或需签放弃清单的逻辑诉求互斥 → 落盘 `tracks/<slug>_YYYYMMDD/{spec,plan}.md`（含放弃清单）并登记 `tracks.md`。
   - **按需只读摸底（`recon`）**：熟悉且边界清晰直接落盘；陌生耦合、跨 `>=3` 模块、零命中知识卡或高品味域先摸底（`.work/recon.md`）再落盘。
- **待办蓄水池（`BACKLOG.md`，L1 按需）**：暂不开轨且不立即动手的近期缺陷、债或审查遗留，按 §4 以 1 行 1 项表格行记入，不与 `tracks.md` 重叠，不塞远期 `[Horizon]`。

## 3. 防翻烙饼急刹（命中即停机找人类校准）
- **短命决策 / 账本重刷**：48h 内 `>= 2` 次原生 `git revert` / 作废轨 / 推翻决策，或 `ACTIVE.md` / 同份 `spec.md` 48h 内重写 `>= 3` 次。
- **异常集中重刷**：源码热点 7 天频次远超本仓中位数且高频增删往返（`drift_radar.py` 报 `STAT_OUTLIER`，无脚本则查近 14 天 `git log`）。
- **否决回摆**：语义上重提 `decisions/archive/`（非 `GRADUATED-`）否决过的路线，且无证伪旧前提的新实测。
- **2-Fix 盲改**：同一问题连修 2 轮未收敛 → 停堆补丁，先造最小复现/诊断探针或对齐状态转移表。

## 4. 执行、沟通与代谢契约

### 4.1 拍板防盲签（Double-Check）
- 请人类确认方案、终局验收、绕圈转向或不可逆回滚前，**顶层先给 10 秒看懂的大白话拍板面**：干完变什么 / 放弃或删什么 / 最大假设或风险。
- 待拍板分叉与规格未写死的 `[未定义 UB]` 须用真实场景讲清前因后果、各选项代价与直率推荐；顺手发现的 `[体验摩擦]` 拆开单列，不藏也不混入 Bug。
- **SHA、退出码、内部指标与详报路径统一下沉附录**；新会话续推先简短回显当前进度与底线后直接开工。

### 4.2 TDD 与断言锁
- **基础纪律**：逻辑与契约走红绿 TDD，按持久模块/领域边界组织测试（禁按临时 Milestone 编号堆大杂烩），测外部行为少打 Mock。
- **高危独立红锁**：核心契约、安全、状态机或高危交互 Milestone 先由独立冷上下文产出**实跑真红灯**，单提纯测试/夹具非 merge commit `<red_sha>`，
  在 `plan.md` 记 `[red_lock: <7-char-sha>]`（同会话降级标 `[DEGRADED: same-session red tests]`；**仅本活跃轨生效，不跨轨冻结**）。
- **实现期只读与争议**：实现期对锁测文件只读（内测另建文件或放 `#[cfg(test)]`，禁改测试配置架空锁测）；
  疑锁测违背 `spec.md` 走 `[TEST_DISPUTE]` 交测试员或人类裁决（禁写手私改，修订保留旧锚点并追加新 `[red_lock]`）。
- **修 Bug 红绿铁律**：修业务 Bug（含 `Review Fixes` 与手测打回）须先写失败复现/契约测试实跑见红再改码转绿
  （仅不影响交互可达性、操作语义与契约输出的纯视觉/措辞/注释微调豁免），且不弱化旧断言。
- **合法减法与重构**：`spec.md` 明确退役旧路径（Zero Bonsai）同步删测，或合并等价表驱动测试致断言行净减但覆盖不倒退时，
  附说明（commit/`git notes`）交冷验放行——**禁为躲 `ASSERTION_DROP` 留僵尸测试或灌水假断言**。

### 4.3 交互 E2E 与绿灯精修
- **验证驱动隔离**：交互驱动只装工作区隔离 dev 依赖 / `.venv` / 非发布脚本（禁进生产依赖、全局安装或埋生产后门）；落地可跑后立刻回写 §5。
- **实态断言（禁浅冒烟）**：用隔离临时与合成数据提交覆盖全部新增/改动交互入口的真实 E2E——
  持久化状态须**先重载/重启再经导出/查询/界面回读断言**（多入口/异步变更验跨视图一致与真实链路），无状态 CLI/只读 UI 核验真实输出/渲染产物；
  禁桩化被测逻辑或以仅截图/无报错/HTTP 200 冒充；证据落 `.work/` 前须脱敏。
- **绿灯精修（Shape & Fine）**：测试全绿后对照 `product.md` 削废码、清旧路径（Zero Bonsai），复跑门禁（并行写手在分片提交前自清）。

### 4.4 提交、阶段冷验与终局停等
- **原子提交与交接**：Milestone 代码与 `plan.md` 合一提交（并行写手禁碰治理文件，合流后由主线独立提交 `plan.md`）。
  每 Phase 末由独立冷上下文验真，通过后在 `plan.md` 补交接快照、持久证据锚点（`HEAD` SHA、可重跑命令/退出码与 1 行摘要）与 `[checkpoint: <7-char-sha>]`
  并单独提交 `plan.md`（**不 `--amend` 已验代码 commit**）。
- **终局审查与前置手测**：中间 Phase 自动推进；Final Phase 门禁全绿后切入全轨 `<track_base>..HEAD` 冷 6 轴审
  （契约与放弃清单 / Zero Bonsai / 边界与结构 / 正确并发与安全 / 品味 / 外部裁判反作弊），停等人类签字。
  - **交互黑盒试吃硬门禁**：涉用户可见 GUI/桌面/Web 或多步有状态交互的活跃 Track（单步无状态 CLI/API 由 `L3` 覆盖）且未签试吃放弃清单时，须实跑零源码黑盒试吃（缺工具先造隔离操控脚本）；
    未跑（含 `SKIPPED`）严禁输出裸 `Pass`（判 `Blocked` 待补试吃或人类签免），已签免标 `Pass（未试吃：已签放弃清单）`。
  - 签了 `L3` 放弃清单或要求前置手测时，先过 Phase 冷验交人类手测（打回修复后须交还复测，或经同意合并至终局签字）再进终局审查。
- **审前收尾与修复重停**：
  - 进终局停等前可独立提交收净本轨零分叉确定性手尾（禁改契约/品味/分叉/锁测或轨外码，轨外入 `BACKLOG` 候选），顶层人话交代、附录列明账与 SHA。
  - 收尾与审后修复守 §4.2 红绿 TDD（先实跑红灯留摘要再改码，高危契约锁 `[red_lock]`）；
    超原 `spec.md` 大改建议另开短轨，属原 `spec.md` 欠账禁正常完结归档（追加正式 Phase 或标 `Superseded` 结转）；
    审后累计 `> 2` 轮或改动 `> 10` 文件时提示回流正轨或另开后续轨。
  - 每次修复冷验须核对累计 `<first_review_HEAD>..HEAD`（首次进终局审查即在 `plan.md` 固化 `first_review_HEAD: <7-char-sha>`，后续刷新 `[checkpoint]` 时不覆写，防跨压缩或跨提交绕过 `[CONTRACT_MUTATION]`），刷新摘要与 `[checkpoint]` 后**停等签字**。
<!-- Provisional: 过夜/goal多轨[R]分支停泊、.work/morning-digest.md与未签字仅.work/drafts/待>=5条真实轨验真，连续5轨零触发即删 -->
- **过夜多轨停泊（`/goal` 无人值守）**：开工先在 `.work/morning-digest.md` 顶部落盘 `mode: unattended-goal`、`base_branch` 与已签队列/依赖（防压缩失忆），仅睡前已签 `spec.md` 与放弃清单的 Track 可动生产码；未签字想法只在基线分支跑只读 `recon` 并将草案落入 `.work/drafts/<slug>/`
  （禁写 `kratos/tracks/` 或 `tracks.md`），汇入 `.work/morning-digest.md`。
  每条已签轨独跑 `kratos/track/<id>` 分支与 `.work/<track_id>/`（开工先核 `.work/morning-digest.md` 与 `git branch --list "kratos/track/*"` 防重跑）；
  若签了需前置手测的 `L3` 放弃清单，在 Final Phase 冷验 + `[checkpoint]` 后即停泊晨报；其余过冷 6 轴审后须先提交 `tracks.md` `[R]` 与 `plan.md` 再切回基线，
  追加状态至 `.work/morning-digest.md`（禁自动归档或覆写共享 `product.md`/`tech-stack.md`；Root 高上下文仅作温和提示，不因水位停排下轨，触及宿主压缩由冷恢复接续）。
  依赖链仅当前轨洁净 `Pass` 且零未决分叉/`[CONTRACT_MUTATION]`/`[未定义 UB]` 才从该分支续跑下轨。
- **宿主降级口径**：有独立子代理禁主动降级；确无子代理时终局审优先提示另开冷窗，确无法另开方可同会话代跑，
  并在发生降级当步即写入 `plan.md` 及报告顶部标 `[DEGRADED: same-session review]`（同会话红测的 `[DEGRADED: same-session red tests]` 同样须当步记入 `plan.md` 并在终局报告置顶）。

### 4.5 归档与代谢（须人类审阅最新终局报告后另轮放行，预授权无效，此前禁归档或清 `.work/`）
- **移档**：完结/废弃/替代轨移出 `tracks.md`、移入 `archive/<id>/` 并在 `archive/index.md` 补 1 行
  （停泊在 `kratos/track/<id>` 分支的轨先合回基线并合解 `tracks.md`；归档前补齐 `plan.md` 终局摘要与 `[DEGRADED]` 锚点；彻底废弃跳过现状覆写仅补 `REJECTED-`；部分交付接棒标 `Superseded` 保 `[Live]` 结转欠账、不标 `REJECTED-`）。
- **现状与资产沉淀**：能力或技术栈有变化时覆写 `product.md` 现状快照（品味基线仅人类编辑）与 `tech-stack.md`（无变化免覆写）；
  涉交互变更或定性 UB 更新 `journeys.md`；沉淀结论/SOP/脚本至 `knowledge/`（支持 `anchors:`，仅 Touch-on-Use 刷新）、`guides/` 与 `scripts/`
  （跨项目通用资产提示毕业导出 Skill），清理 `.work/<track_id>/`（无其余停泊轨或草案时再清空 `.work/`）。
- **`ACTIVE.md`（默认 `<= 15`，Code Eats Prose）**：已入 CI 100% 机械拦截且报错自解释的规则归档为 `GRADUATED-<slug>.md`，不抄回 `AGENTS.md`/`tech-stack.md`；
  自然过期直接删；仅实证死胡同存 `REJECTED-<slug>.md`；超上限先压缩或拆 L1 知识卡，确需扩容经人类拍板直调额度。
- **`BACKLOG.md`（L1 按需，1 行 1 项表格行，顶标 `cap: 30`）**：升轨在建轨提交移出，Tiny Bypass 修完/过期直接删行（不计 `1–2 文件` 上限、禁留墓碑行），
  远期降级入 `product-ambitions.md`（`[Horizon]`）；由 `drift_radar.py` 计行（裸机目测），**`>= 80%` 或满额提醒人类清理或扩容**（满额新增前先腾位或扩容）；禁并行写手直改或混入业务提交。

## 5. 本项目外部裁判命令（`L0`–`L4`）
<!-- 填真实命令；暂缺标 `[TBD: bootstrap]`，永不适用标 `N/A (<reason>)`（L1.5/L3-perf 可选可删，其余勿删行）。L1 守契约与 tech-stack §2 禁依赖；L1.5 供 GUI/渲染/仿真/复杂状态机无头步进；L3 黑盒与 L3-perf 性能物理隔离；L4 独立通道出低熵覆盖/重复度摘要 -->
- `L0` 快速单测：`<cmd>`
- `L1` 契约/边界：`<cmd>`
- `L1.5` 无头仿真/外置裁判 *(可选)*：`<cmd>`
- `L2` 集成/静态分析/格式化：`<cmd>`
- `L3` 实机/端到端黑盒：`<cmd>`
- `L3-perf` 纯净性能 *(可选，与 L3 物理隔离)*：`<cmd>`
- `L4` 覆盖率/重复度/结构健康 *(骨架落地后补齐)*：`<cmd>`

**门禁契约**：
- **禁擅改**：未经拍板禁删改、弱化或降级已配 `§5` 为 `N/A`/`[TBD: bootstrap]`。
- **判 `Blocked`**：非纯文档轨 `L0`/`L1` 或未签放弃的涉交互 `L3` 若缺失/`<cmd>`/`[TBD: bootstrap]`/裸或过期 `N/A`，判 `Blocked`（先补齐、补签 `L3` 放弃或回滚）。
- **入非阻断盲区**：其余缺口（不含可选 `L1.5`/`L3-perf`）不阻断 `Pass`，须显式呈报并核查 `N/A (<reason>)` 是否过期。
