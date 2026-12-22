# Kratos Repo Micro-Kernel (`PROTOCOL.md`)

> 即使未装任何外部插件，遵循本页契约即可无缝接手并保持账本洁净。

## 1. 渐进加载漏斗（L0 -> L1 -> L2）
- **L0（每次必扫）**：本文件 + `tracks.md` + `decisions/ACTIVE.md`（扫标签/标题）+ `knowledge/index.md`（扫标签/标题）。
- **L1（按需点开）**：活跃 `tracks/<id>/{spec,plan}.md`、`BACKLOG.md`（登记待办、开轨或归档时按需读）、命中知识卡与决策、`product.md`、`tech-stack.md`、可选 `journeys.md`（交互旅程，按需读）及 `AGENTS.md` 挂接的专有 SOP（`kratos/guides/` 或 `.agents/skills/`）。`product-ambitions.md` 仅用于决策防焊死，**禁止当期抢跑**。
- **L2（日常不读）**：`archive/`（含 `archive/index.md`）与 `decisions/archive/`，仅排查旧否决回摆或考古时翻阅。

## 2. 四档任务分流
1. **Tiny Bypass**：1–2 文件局部小修，直改、跑测试、提交，免开 Track。
2. **Spike**：目标模糊、诉求打架或上限未知 → 在 `.work/spikes/<slug>/` 或独立分支锁定「1 问题 + 最小裁判」，**严禁建正式 Track 或写 `ACTIVE.md`**；实验代码丢弃，证伪路线落档 `decisions/archive/REJECTED-<slug>.md`。
3. **Fast Track**：边界清晰 → 直接落盘 `tracks/<slug>_YYYYMMDD/{spec,plan}.md` 并登记 `tracks.md`。
4. **Deep Track**：陌生耦合或高品味敏感 → 先只读摸底（`.work/recon.md`）→ 签清放弃清单 → 落盘含起始锚点的 `spec.md`/`plan.md`（推荐清屏开新窗开工）。
- **待办蓄水池（`BACKLOG.md`，L1 按需）**：暂不开轨且不立即动手的近期缺陷、债或审查遗留，按 §4 规则以 1 行记入 `BACKLOG.md`，不与 `tracks.md` 重叠，不塞远期 `[Horizon]`。

## 3. 防翻烙饼急刹（命中即停机找人类校准）
- **短命决策 / 账本重刷**：48h 内 `>= 2` 次原生 `git revert` / 作废轨 / 推翻决策，或 `ACTIVE.md` / 同份 `spec.md` 48h 内重写 `>= 3` 次。
- **异常集中重刷**：源码热点 7 天频次远超本仓中位数且高频增删往返（`drift_radar.py` 报 `STAT_OUTLIER`，无脚本则查近 14 天 `git log`）。
- **否决回摆**：语义上重提 `decisions/archive/`（非 `GRADUATED-`）否决过的路线，且无证伪旧前提的新实测。
- **2-Fix 盲改**：同一问题连修 2 轮未收敛 → 停堆补丁，先造最小复现/诊断探针或对齐状态转移表。

## 4. 执行、沟通与代谢契约
- **拍板防盲签（Double-Check）**：请人类确认方案、终局验收、绕圈转向或不可逆回滚前，先在顶部用几句大白话亮明「干完变什么 / 放弃或删什么 / 最大假设或风险」；新会话续推先简短回显当前进度与核心底线后直接开工。
- **TDD 与断言锁**：逻辑与契约走红绿 TDD，按持久模块/领域边界组织测试（禁按临时 Milestone 编号堆大杂烩），测外部行为少打 Mock。核心契约、安全、状态机或交互 Milestone 先由独立冷上下文（或前置红灯提交）产出**实跑真红灯**，单独提交纯测试/夹具非 merge commit `<red_sha>` 并在 `plan.md` 记 `[red_lock: <7-char-sha>]`（单轨合流并行波次可由写手交付无锁快检测试、由单轨合流者按 Phase 批合验红锁为一个 `<red_sha>`；可选 Track 级外边界黑盒测试先存隔离分支/ref 不入主干也不打 `skip/ignore`，待对应 Phase 激活作为纯新增文件随 `<red_sha>` 锁入；同会话降级标 `[DEGRADED: same-session red tests]`；**仅限本活跃轨生效，不跨轨冻结**）。实现期对锁测文件只读（内测另建文件或放 `#[cfg(test)]`，禁改测试配置架空锁测）；修业务 Bug 增补回归测试而不弱化旧断言；疑锁测违背 `spec.md` 走 `[TEST_DISPUTE]` 交测试员或人类裁决（禁写手私改，修订保留旧锚点并追加新 `[red_lock]`）。**合法减法与重构**：`spec.md` 明确退役旧路径（Zero Bonsai）同步删测，或合并为等价表驱动/参数化测试导致字面断言行净减但覆盖不倒退的，附简短说明（commit/`git notes`）交冷验核对放行——**禁为躲 `ASSERTION_DROP` 留僵尸测试或灌水假断言**。
- **交互 E2E 与验证驱动（涉及 UI/CLI/API 或有状态交互）**：
  - 驱动只装工作区隔离 dev 依赖 / `.venv` / 非发布脚本（严禁混入生产依赖、全局安装或埋生产测试后门）；前置驱动/裁判落地可跑后立刻回写 §5。
  - 用隔离临时数据与合成假数据提交覆盖全部新增/改动交互入口的真实 E2E：持久化状态须**先重载/重启再经程序导出/查询/界面回读断言**（多入口/异步变更须验跨视图一致与命中真实链路），无状态 CLI/只读 UI 核验真实输入→输出/渲染产物；严禁桩化被测系统自身逻辑，或以仅截图/无报错/HTTP 200 冒充；证据落 `.gitignore` 的 `.work/` 前须脱敏。
- **绿灯精修（Shape & Fine）**：测试全绿后对照 `product.md` 削废码、清旧路径（Zero Bonsai），复跑门禁（单轨合流并行模式下，写手交工前先做单分片静态清理、免跑重门禁，跨分片减法精修在波次合流全绿后统一收口复验）。
- **提交与阶段冷验**：
  - Milestone 代码与 `plan.md` 合一提交（验证摘要附 commit 正文或 `git notes`；并行写手禁碰 `plan.md` 与 `BACKLOG.md`——单轨合流模式下写手交付无锁快检后的纯净改动，由单轨合流者批量合入并统一验红/验绿提交，再由主 Worker 独立落盘 `plan.md`）。
  - 每 Phase 末由独立干净上下文验真；通过后在 `plan.md` 补简洁交接快照、持久证据锚点（`HEAD` SHA、可重跑命令/退出码与 1 行摘要；`.work/` 产物仅归档前有效）与 `[checkpoint: <7-char-sha>]`（取已验代码 commit）并单独提交 `plan.md`（**不 `--amend` 已验代码 commit**）。
  - **终局审查、黑盒试吃与前置手测**：中间 Phase 自动推进；Final Phase 门禁全绿后切入全轨 `<track_base>..HEAD` 冷 6 轴审查（契约与放弃清单 / Zero Bonsai / 边界与结构 / 正确并发与安全 / 品味 / 外部裁判反作弊），涉用户可见交互时按需加跑零源码黑盒试吃（缺工具可先造隔离操控脚本，报告落宿主会话临时目录或 `.work/playtest/`），合流停等人类签字。若签了 `L3` 放弃清单或人类要求前置手测，先经 Phase 冷验留 `[checkpoint]` 交人类手测（打回修复后须交还人类复测确认，或经其同意合并至终局签字），再进终局审查。
  - **收尾、修复重停与降级口径**：进终局停等前可先对本轨零分叉确定性手尾独立提交收净（禁擅改契约/品味/分叉或轨外代码，轨外入 `BACKLOG` 候选）并在顶置摘要明账列 SHA；凡收尾或审后修复，均须对照未结项补跑 `<pre_fix_HEAD>..HEAD` 独立冷验、刷新摘要与 `[checkpoint]` 后**停等签字**。有独立子代理禁主动降级，确无子代理时终局审优先提示人类另开冷窗，确无法另开方可同会话代跑，且须在报告顶部与 `plan.md` 对应 Phase/终局区均标 `[DEGRADED: same-session review]`。
- **归档与代谢（须在人类审阅最新终局报告/复验摘要后明确放行，审前/修前预授权不生效，严禁擅自归档或清 `.work/`）**：
  - 完结/废弃/替代轨移出 `tracks.md`，移入 `archive/<id>/` 并在 `archive/index.md` 补 1 行（归档前补齐 `plan.md` 终局区验证摘要与 `[DEGRADED]` 锚点；彻底废弃跳过 `product.md` 现状覆写、仅补 `REJECTED-`；部分交付新轨接棒标 `Superseded` 保 `[Live]` 结转未结门禁、不标 `REJECTED-`）。
  - 覆写更新 `product.md` 现状快照（**品味基线仅限人类编辑**）、`tech-stack.md` 与（若有）`journeys.md`；沉淀结论/SOP/脚本至 `knowledge/`（支持 `anchors:`，仅 Touch-on-Use 刷新）、`guides/` 与 `scripts/`（跨项目通用资产提示可毕业导出独立 Skill），清空 `.work/`。
  - `ACTIVE.md` 守 **Code Eats Prose**（默认 `<= 15`）：已入 CI 100% 机械拦截且报错自解释的规则，移出并以 `GRADUATED-<slug>.md` 归档，不再抄回 `AGENTS.md`/`tech-stack.md`；自然过期直接删；仅实证死胡同存 `REJECTED-<slug>.md`；超上限先压缩或拆去 L1 知识卡，确需扩容经人类拍板直调顶部额度。
  - `BACKLOG.md` 守动态额度（L1 按需读，1 行 1 项，顶部 `<N> / <上限>` 默认 `30`）：升轨在建轨提交移出，Tiny Bypass 修完/过期直接删行留 Git 史（不计 `1–2 文件` 上限、禁留墓碑行），远期降级入 `product-ambitions.md`（`[Horizon]`）；增删同步顶部计数，**`>= 80%` 或满额提醒人类清理、代谢或调高额度**（满额新增前须先腾位或扩容）；严禁并行写手直改或混入业务 Milestone 提交。

## 5. 本项目外部裁判命令（`L0`–`L4`）
<!-- 由 kratos-setup 填入真实命令；暂缺标 `[TBD: bootstrap]`，确属永远不适用标 `N/A (<reason>)`（L1.5 可选可删，其余勿删行） -->
- `L0` 快速单测：`<cmd>`
- `L1` 契约/边界：`<cmd>`
- `L1.5` 无头仿真/外置裁判 *(可选)*：`<cmd>`
- `L2` 集成/静态分析/格式化：`<cmd>`
- `L3` 实机/端到端黑盒 vs 纯净性能 *(物理隔离)*：`<cmd>`
- `L4` 覆盖率/重复度/结构健康 *(骨架落地后补齐)*：`<cmd>`

**门禁契约**：
- **禁擅改**：未经人类拍板，禁止删改、弱化或将已配 `§5` 命令降级为 `N/A`/`[TBD: bootstrap]`。
- **判 `Blocked`**：非纯文档轨（触及源码/脚本/构建或运行配置）的 `L0`/`L1`，或涉交互改动且未签放弃清单的 `L3`，若缺失、为 `<cmd>`/`[TBD: bootstrap]`/裸 `N/A`，或既有 `N/A (<reason>)` 已因演进过期，须判 `Blocked`（阻断阶段推进与放行归档，须先补齐门禁、补签 `L3` 放弃清单或回滚）。
- **入非阻断盲区**：其余未触发 `Blocked` 的缺口（`L0`–`L4` 不含可选 `L1.5` 中缺失、`<cmd>`、`[TBD: bootstrap]`、裸 `N/A` 或已签放弃清单项）不阻断 `Pass`，但须显式呈报人类，并同步核查既有 `N/A (<reason>)` 是否过期。
