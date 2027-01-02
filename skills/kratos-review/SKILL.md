---
name: kratos-review
description: >-
  对已完成 Track 或变更范围做 6 轴实证审查、归档提纯（仓内沉淀 + 可迁移 Skill 毕业吐出 + ACTIVE 代谢）或逻辑回滚时使用；
  不用于日常开发推进或新建轨道。
---

# Kratos Review（6 轴实证审查 + 归档提纯与逻辑回滚）

**核心反模式**：凑风格模板、放过并发/泄漏、HITL-4 用术语墙盖过人话拍板、`Review Fixes` 跳过先红后绿，或让知识/工具只增不减。

## 1. 6 轴实证审查（裁运分离）
- **范围分流**：彻底废弃轨跳过 6 轴审，经 §2 核是否回滚并获确认后按 §3 移档（跳现状回写）；`Superseded` 轨仅冷审主干已交付提交。
- **冷审隔离**：
  - 主线定位 Track（或范围），预跑 `L4`（若已配）与 `python -B <plugin_dir>/scripts/drift_radar.py --repo .`（有 `radar_since_sha` 带上）；
    `verify_scope.py`（活跃 Track 带 `--locks-from-plan <plan.md>`）由冷审亲跑（禁热会话代跑），门禁按 `PROTOCOL.md §5` 判定。
  - **禁热会话自审**：承接热会话时，将 `<track_base>..HEAD`、`spec/plan/product/product-ambitions/tech-stack`、命中 SOP、`L4`/雷达输出、`PROTOCOL.md §5` 与 6 轴全文
    （零作者辩解，展开绝对脚本路径）委冷 `e2a-verifier.md`（按 `agy-models.md` 选 Judge 档；降级见 `PROTOCOL.md §4`）。新冷窗可直跑。
  - **黑盒试吃与静动并行**：涉用户可见 GUI/桌面/Web 或多步有状态交互的活跃 Track 且 `L0`–`L3` 已绿（非只读/无活跃轨）时，
    经独立 `invoke_subagent`（`self`、Judge 档，**禁入编码/审校 `/swarm` 看板**、**禁以 `browser` 替代**）派零源码 `playtester.md`
    （缺工具最多派 1 轮 `toolsmith.md` 落 `.work/tools/`，仍缺记 `SKIPPED`；端口冲突串行），仅收纯文本摘要与路径。`/swarm` 重轨按 `swarm-scheduler.md §3` 静动并审、Fail-Closed 聚合。

沿 6 条轴核验（**审查轮只取证不改码**）：
1. **契约与放弃清单**：必保项、数值预算与外部裁判全实测通过，无偷跑 `product-ambitions` 或越界实现放弃项。
2. **Zero Bonsai**：无 `0`-caller 空壳、残留旧路径/兼容垫片或不同步影子状态。
3. **边界与结构健康**：核 `tech-stack.md` 依赖、接口/序列化一致、重复度与 `L4` 覆盖/热点。
4. **正确性、并发、资源与安全**：线程所有权、锁/句柄/内存泄漏、异常与重试边界、输入/密钥安全（禁生产后门或未脱敏证据）及专有 SOP。
5. **品味与反代码暗话**：对照 `product.md` 揪防御废码、脆 Mock、晦涩缩写、炫技抽象或含糊报错。
6. **外部裁判与反作弊**：冷裁判真命中门禁、`git diff` 无擅改断言或 `§5`、性能未开重校验层；涉交互按 `e2a-verifier.md §3` 覆全入口。

## 2. 自治收尾、汇报与修复闭环
- **审前零分叉自治收尾**（仅活跃 Track Final Phase；无活跃轨默认严格只读；“仅审不改”或 `Blocked` 跳过）：
  - 进 HITL-4 前，对冷审/试吃抓出的**本轨零取舍确定性手尾**（实现 Bug、`0`-caller 死桩、漏断言、`[真 Bug]`），走 `Review Fixes` 独立提交收净并冷复验（上限 2 轮，未收敛交拍板；`[真 Bug]` 补 E2E 断言）；
  - **禁改契约、`product.md` 品味、`spec.md` 边界、分叉、锁测、轨外码或 `[未定义 UB]`/`[体验摩擦]`**。
- **人类手测清单 Artifact（按 `PROTOCOL.md §4.4` 主动交付；不替代试吃硬门禁，缺 `L0`/`L1` 判 `Blocked` 跳过）**：主控传唯一目标路径——已跑最新 `playtester` 覆当前交互改动直用其 `manual-verify-<track_id>.md`；否则（含涉交互/感知 `Review Fixes` 未重跑 `playtester`，禁复用修前旧单）派零源码只读 `Fast 默认`（`invoke_subagent` `research`，按 `agy-models.md`）仅读 `spec.md`、`journeys.md` 与透传冷 `e2a-verifier` 盲区/已覆摘要、入口及未结 `[未定义 UB]`/`[体验摩擦]` 摘要，主线原样落盘禁改写。
- **两层汇报**：同会话降级置顶 `[DEGRADED: same-session review]` / `[DEGRADED: same-session red tests]`；SHA、退出码、命令与详报路径下沉附录。
  - **顶层 · 人话拍板面（10 秒看懂拍板）**：
    1. **结论与变化**：标 `Pass` / `Fail` / `Blocked`——未豁免缺陷、`[真 Bug]`、未决分叉或 `[CONTRACT_MUTATION]` 必 `Fail`；
       **交互试吃硬门禁**：涉用户可见 GUI/桌面/Web 或多步有状态交互的活跃 Track（含 HITL-4 后涉此类交互修复；单步无状态 CLI/API 由 `L3` 覆盖）未签试吃放弃清单且未跑 `playtester`（含 `SKIPPED`）时，**严禁输出裸 `Pass`**，判 `Blocked（待补黑盒试吃或人类签免）`（已签免标 `Pass（未试吃：已签放弃清单）`）；仅未约定 `[未定义 UB]`/`[体验摩擦]` 不阻断 `Pass`。简述变了什么、删/放弃了什么、收尾修了什么。
    2. **阻断与契约核对**：残留缺陷/卡点（无写 0）；若触发 `[CONTRACT_MUTATION]` 必须并列 `spec.md` 改前→改后与松动 `[red_lock]`，未经亲核禁归档。
    3. **拍板项、盲区与手测入口（物理分开）**：设计分叉与 `[未定义 UB]` 用真实场景讲清后果与推荐；试吃 `[体验摩擦]` 单列明示非 Bug；按 `PROTOCOL.md §5` 实报盲区（已签免或无活跃轨未跑试吃附 1 句原因）；有手测直挂 `manual-verify-<track_id>.md` 链接，纯机验明写「人工手测：无」。
    4. **下一步选项**：给出处置选项（含待拍板或 `[CONTRACT_MUTATION]` 时提醒显式表态，禁裸「放行归档」）。
  - **下沉 · 审计附录**：门禁与冷验总览、自治收尾明账（发现→SHA→冷复验）、证据（`HEAD` SHA、命令/退出码、脱敏路径）、缺陷 `file:line`、轨外 `BACKLOG` 候选、归档代谢项与候选毕业 Skill。
- **硬停顿（HITL-4）**：
  - `Blocked` 置顶阻断并**禁给「放行归档」**，仅给：补门禁/试吃 / 补签 `L3` 或试吃放弃（`L0`/`L1` 不可豁免）/ 逻辑回滚。
  - 其余列选项（活跃 Track：补修再验 / 仅审不改 / 逻辑回滚 / 放行归档；**无活跃轨禁列「放行归档」**；`Fail` 须修、回滚或豁免非契约项；`[CONTRACT_MUTATION]` 逐条亲核）
    并**立刻停等**——须人类审阅本最新报告后另轮放行（预授权无效），此前禁归档或清 `.work/`。
  - **过夜多轨 `/goal` 停泊**：无人值守批跑按 `<plugin_dir>/references/overnight-goal.md` 在独立分支提交 `tracks.md` `[R]` 并汇入 `.work/morning-digest.md`（禁自动归档）。
- **「Review Fixes」TDD、大改分流与分级冷复验**：
  - **先红后绿**：涉行为/契约/权限/状态机/可测交互须先红后绿并留红灯摘要（纯视觉/措辞/注释微调与 `0`-caller 死桩删除豁免；高危单提 `[red_lock]`；模糊反馈禁弱化 `spec.md`/锁测，明确改契约走 `[TEST_DISPUTE]` 触发 `[CONTRACT_MUTATION]`），
    独立提交不 `--amend`；**分档纪律**：审前自治收尾与审后 `Review Fixes`（`<=2` 轮且非安全/非并发/未改 `[red_lock]` 契约）的常规 `fixer` 默认走 `Fast 默认`（多模块复杂耦合或首轮未收敛升 `Fast 深度`），仅同错连修 2 轮未果或触及高危/契约变更才升 `Judge`。多栈并行 `fixer` 仅限经 `/swarm` `share` + `integrator merge-wave` 调度（禁共写 `inherit`）。
  - **大改防偷渡**：超原 `spec.md` 大改建议先归档再开短轨；原 `spec.md` 欠账禁正常归档（追加 Phase 切回 `kratos-work`，或 `Superseded` 结转且 `product.md` 禁写未达标能力，或签字削范围）。
    累计 `> 2` 轮或 `> 10` 文件（`verify_scope.py --review-fix` 报非阻塞 `REFLOW_REQUIRED`）时提示回流 `kratos-work` 或另开后续轨。
  <!-- Provisional: 审前零分叉单栈小手尾增量复验条款待 >=5 条真实轨以 agy-telemetry compare 结账转正或回滚，连续 5 轨零触发即删 -->
  - **分级冷复验**：`fixer` 跑复现与局部快检；冷 `e2a-verifier` 亲跑 `verify_scope.py --repo . --base <track_base> --locks-from-plan <plan.md>`（勿带 `--review-fix`），另对首审前 `<pre_fix_HEAD>` 单跑 `--review-fix` 累计计轮（分级条件与验章细则见 `e2a-verifier.md §2–§3`）：
    - **增量复验**（审后 `Fast 深度`，首进 HITL-4 前保 `Judge 常规`）：单栈非核心小修且累计 `<=2` 轮，跑受影响栈当前 `HEAD` 门禁（禁复用旧章，免 `L4`）+ 累计 `verify_scope.py`；
    - **全量复验**（`Judge 常规`/`顶档`）：其余（含 `[真 Bug]`/E2E/跨栈/核心/契约/`[red_lock]`/裁决或门禁脚本/有状态交互/`>2` 轮）跑全栈 `L0`–`L3`（涉多组件或有状态交互补 `playtester`）。更新 `plan.md` 停 HITL-4；豁免记 `git notes`。

## 3. 归档提纯与代谢（仅活跃 Track；须 HITL-4 另轮放行，细则见 `PROTOCOL.md §4.5`）
1. **现状基座**：有实质变化才覆写 `product.md`（品味基线仅人类编辑）与 `tech-stack.md`；涉交互变更或定性 UB 更新 `journeys.md`。
2. **内外资产（Touch-on-Use）**：派 `librarian.md`（低幻觉档）合入 `knowledge/` 并仅刷触及 `[Stale?]` 卡；专有 SOP 入 `kratos/guides/` 挂 `AGENTS.md`（工具闭环入 `.agents/skills/`）；
   长期脚本由 `.work/tools/` 转正入 `scripts/` 并清理 `.work/<track_id>/`（无其余停泊轨或草案时再清 `.work/`）；跨项目通用资产获同意后参照 `agentic-core`、`skill-taste` 毕业导出 `<name>/SKILL.md`。
3. **账本代谢与搬移**：守 `ACTIVE.md` 额度与 Code Eats Prose，代谢 `BACKLOG.md`；停泊分支 `kratos/track/<id>` 先合回基线并合解 `tracks.md`，
   补齐 `plan.md` 终局摘要（含 `[checkpoint]` 与降级标签），移入 `kratos/archive/<id>/`、更新 `tracks.md` 与 `archive/index.md`，
   提交 `chore(kratos): archive '<id>' and distill context`。归档完若上下文偏重，可在交互态顺手提示可选清屏/换窗，但禁借此拒开已签新轨或中止 `/goal`。

## 4. 干净逻辑回滚（按需触发）
- 结合 `git log` 与 `[checkpoint]` 锁范围，顶置人话 Double-Check 亮明回退提交、影响文件、未提交风险及**是否已 push 共享远端**。
- 默认逆序 `git revert`；仅人类明确同意且核清远端才做破坏性 `reset`。还原 `plan.md`/`tracks.md` 并清失效 `[checkpoint]`/`[red_lock]`，复跑 `L0` 验洁净。
