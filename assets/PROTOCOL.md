# Kratos Repo Micro-Kernel (`PROTOCOL.md`)

> 即使你没有任何外部 Skill，只需遵循本页契约即可无缝接手并维持账本整洁。

## 1. 渐进式加载漏斗（L0 -> L1 -> L2）
- **L0（每次必扫）**：本文件 + `tracks.md` + `decisions/ACTIVE.md`（仅扫标签/标题）+ `knowledge/index.md`（仅扫标签/标题）。
- **L1（按需点开）**：仅打开当前活跃 `tracks/<id>/{spec,plan}.md`、标签命中的知识卡与决策、`product.md`（现状与品味）、`tech-stack.md`，以及 `AGENTS.md` 中挂接的专有 SOP（裸机纯文档放 `kratos/guides/`，宿主自动发现工具闭环放 `.agents/skills/`，仅触及对应领域时加载）。`product-ambitions.md` **只用于架构决策防焊死未来，严禁当期抢跑实现**。
- **L2（默认不可见）**：日常开发不读 `archive/`（含已归档轨道索引 `archive/index.md`）与 `decisions/archive/`（仅在排查“否决项回摆”或人类点名考古时翻阅）。

## 2. 四档任务分流（不杀鸡用牛刀，也不把探索当施工）
1. **Tiny Bypass**：1–2 文件局部小修，直接改代码 + 跑对应测试 + 提交，免开 Track（若立下新跨轨规矩，补录 `ACTIVE.md`）。
2. **Spike（定向探索）**：目标模糊、诉求打架或物理上限未知时，**禁止建正式 Track 或写 `ACTIVE.md`**。在仓库根 `.work/spikes/<slug>/` 或独立分支锁定「1 个核心问题 + 最小观测裁判」，跑出真数据/画面交人类拍板；证伪路线切回主分支按 `decisions/archive/REJECTED-<slug>.md`（`#` 标题含机制词）落档，实验代码用完丢弃。
3. **Fast Track**：边界清晰、熟悉模块 -> 直接在 `tracks/<slug>_YYYYMMDD/` 落盘 `spec.md` + `plan.md` 并同步登记 `tracks.md`（`[ ] -> [~] -> [x]`）进入执行闭环。
4. **Deep Track**：陌生耦合、架构分叉或高品味敏感 -> 先只读摸底（仓库根 `.work/recon.md`）→ 挑明矛盾并签清**放弃清单** → 在 `tracks/<slug>_YYYYMMDD/` 落盘含**非排他起始锚点**的 `spec.md` + `plan.md`（推荐在此清屏抽水切干净会话开工，卸掉前期讨论残影）。

## 3. 防翻烙饼急刹（命中任一即停机喊人；裸机可用近 14 天 `git log` 自查）
- **短命决策 / 账本重刷**：48h 内出现 `>= 2` 次原生 `git revert` / 作废 Track / 推翻 `DEC`，或受监控账本（`ACTIVE.md` / 同一 `spec.md`）48h 内重写 `>= 3` 次。
- **相对基线异常集中重刷**：源码热点 7 天改动频次远高于本仓中位数且呈现高频增删往返（`drift_radar.py` 报 `STAT_OUTLIER`，按作者数缩放，语言与提交风格无关）。
- **否决回摆**：新提案在语义上重提 `decisions/archive/`（非 `GRADUATED-`）曾否决的路线，却无证伪旧前提的新实测数据。
- **2-Fix 盲改**：同一问题连修 2 轮未收敛或陷入黑盒猜测 -> 立刻停堆补丁，先造最小复现/诊断探针或对齐状态转移表。

## 4. 执行、交接与新陈代谢
- **防人类盲签 Double-Check**：凡交人类拍板方案、终局签字、绕圈转向或不可逆删除/回滚，先在最顶部给 **3 行人话摘要**（干完变什么 / 明确放弃或删什么 / 不可逆风险或最大假设）；新会话续推先用 2 行回显当前 Phase 与已签底线。
- **量化护栏 + 断言锁**：逻辑与契约走红绿 TDD，测外部行为少打 Mock；**测试跑出预期红灯并落盘后即自动锁定，实现阶段未经人类允许不得删改弱化断言**。
- **绿灯后减法精修（Shape & Fine）**：测试全绿只代表无错；提交前按 `product.md` 品味基线削掉防御性废码、拉平嵌套、顺直命名，复跑 `spec.md` 指定门禁（默认 `L0`–`L2`）全绿。
- **单次原子提交与 Phase 冷验交接**：
  - 每 Milestone 将代码与 `plan.md` 合一提交（在 commit 正文或 `git notes` 附简洁验证摘要）。
  - 每 Phase 末跑干净上下文独立验真（守 5 不变量：能力匹配、校验与性能物理隔离、无静默降级、后台进程必清、反断言作弊；无独立子代理须明标 `[同会话降级：未经独立冷审]`）。
  - 验真通过后，在 `plan.md` 该 Phase 末补 **3 行快照**（核心改动面 / 接口变更 / 下阶段暗坑），取**已验代码 HEAD** 的 `[checkpoint: <7-char-sha>]` 后单独提交 `plan.md`（**严禁 `--amend` 已验代码 commit**）。
  - 中间 Phase 自动推进，Final Phase 须由冷上下文独立执行全轨 6 轴审查后交人类做终局签字。
- **归档提纯与三态代谢（稳态防膨胀）**：
  - Track 完工/废弃/替代后**从 `tracks.md` 移出**，移入 `archive/<id>/` 并在 L2 `archive/index.md` 补 1 行（彻底废弃仅补 `REJECTED-`；部分已交付由新轨接棒标 `Superseded` 并结转未结门禁，**不标 `REJECTED-`**）。
  - 覆写更新 `product.md` 现状快照（品味基线仅限人类编辑）与 `tech-stack.md`；沉淀有效结论/SOP/脚本至 `knowledge/`（可带 `anchors: [path]` 供 `[Stale?]` 提醒，仅 Touch-on-Use 刷新本轨触及项）、`guides/` 与 `scripts/`（**跨项目通用工具/SOP 提示可毕业吐出为独立 Skill**），清空 `.work/`。
  - `decisions/ACTIVE.md` **硬上限 <= 15 条（Code Eats Prose）**：已被 CI/测试 100% 机械拦截且报错自解释的规则 → 从 `ACTIVE.md` 移出并以 `GRADUATED-<slug>.md` 归档，**不再复读进 `AGENTS.md`/`tech-stack.md`**；自然过期/被替代条目 → 直接删除（Git 留痕）；仅实证证伪的死胡同 → 归档为 `REJECTED-<slug>.md` 防回摆；满额无过期 → 同类压缩。

## 5. 本项目外部裁判命令（`L0`–`L4`）
<!-- 由 kratos-setup 填入真实命令；删掉不适用项，不留占位符 -->
- `L0` 快速单测：`<cmd>`
- `L1` 契约/边界：`<cmd>`
- `L1.5` 无头仿真/外置裁判 *(可选)*：`<cmd>`
- `L2` 集成/静态分析/查重：`<cmd>`
- `L3` 实机验证 vs 纯净性能 *(物理隔离)*：`<cmd>`
- `L4` 覆盖率/结构雷达 *(Phase/Review 按需)*：`<cmd>`
