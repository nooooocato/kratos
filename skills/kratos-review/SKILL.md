---
name: kratos-review
description: >-
  对已完成 Track 或变更范围做 6 轴实证审查、归档提纯（仓内沉淀 + 可迁移 Skill 毕业吐出 + ACTIVE 代谢）或逻辑回滚时使用；
  不用于日常开发推进或新建轨道。
---

# Kratos Review（6 轴实证审查 + 归档提纯与逻辑回滚）

**核心反模式**：用固定模板凑空洞风格建议、放过并发/泄漏硬伤，或让知识与工具只增不减。

## 1. 6 轴实证审查（裁运分离）
- **范围分流**：彻底废弃轨跳过 6 轴代码审查，但仍须经 §2 核查已提交代码是否需先回滚并获人类确认放行，随后按 §3 清理 `.work/`、`ACTIVE.md`/`BACKLOG.md` 与移档（跳过 §3.1 现状回写）；部分交付接棒的 `Superseded` 替代轨仅冷审保留在主干的已交付提交。
- **冷审隔离**：
  - 主线先定位 Track（或指定范围），预跑 `L4` 雷达（若已配置）与 `python <plugin_dir>/scripts/drift_radar.py --repo .`（带 `radar_since_sha` 若有，留意 `[Stale?]` 卡、`BACKLOG.md` 额度与 `PROTOCOL.md §5` 缺口提示）；`verify_scope.py` 由冷审亲自执行（禁热会话代跑），门禁阻塞与盲区按 `PROTOCOL.md §5` 判定。
  - **若承接自作者热会话（如 `kratos-work` Final Phase），严禁自审**：将全轨 `<track_base>..HEAD`、`spec/plan`（含全部 `[red_lock]`）/`product/product-ambitions/tech-stack`、命中 SOP、`L4`/雷达输出、`PROTOCOL.md §5` 及下方 6 轴全文（零作者辩解）整体委托给冷上下文 `e2a-verifier.md`（按 `<plugin_dir>/references/agy-models.md` 配不低于写手的 Gemini 旗舰高档；确无子代理且无法另开冷窗时的降级口径见 `PROTOCOL.md §4`）。
  - 人类新开冷窗调用则当前会话可直接执行。
  - **黑盒试吃与静动拆分（按需）**：本轨触及用户可见交互且 `L0`–`L3` 门禁已绿（非“仅审不改”）时，按需派冷上下文 `playtester.md`（缺操控/对账工具时最多派 1 轮 `toolsmith.md` 落 `.work/tools/`，仍缺或需改代码/依赖则记 `SKIPPED` 入盲区；有端口/文件锁冲突则在冷审门禁后串行），仅收回纯文本摘要与报告路径。`/swarm` 下可将 6 轴中的**纯静态只读审校**（读冻结 `<sha>`、不跑 `verify_scope.py`、不碰构建或未忽略路径）与动态 `L0`–`L4` / `playtester`（独占 `CPU-Build`/`GPU-Env` 1 槽）并行错峰执行；**汇总严格 Fail-Closed**（任一 `Blocked` 即 `Blocked`、任一 `Fail` 即 `Fail`，热会话主理人严禁降级或豁免子裁判 `Fail`）。

沿 6 条轴核验：
1. **契约与放弃清单**：必保项、数值预算与外部裁判是否全数实测通过，有无偷跑 `product-ambitions` 或越界实现放弃项。
2. **Zero Bonsai**：有无 `0`-caller 空壳、残留旧路径/兼容垫片或不同步影子状态。
3. **边界与结构健康**：核查 `tech-stack.md` 模块依赖、接口/序列化一致性、重复度与 `L4` 覆盖率/热点。
4. **正确性、并发、资源与安全**：线程所有权、锁/句柄/内存泄漏、异常与重试边界、输入与密钥安全（含测试驱动/后门混入生产或证据未脱敏），以及是否遵守已挂专有 SOP。
5. **品味与反代码暗话**：对照 `product.md` 揪出防御性废码、脆 Mock、晦涩缩写、炫技抽象或含糊报错。
6. **外部裁判实跑与反作弊**：确认冷裁判实跑命中门禁、`git diff` 无擅改断言/用例或 `PROTOCOL.md §5`、性能未在重校验层下测得；涉交互改动须按 `e2a-verifier.md` #2 实测覆盖全部入口（已签 `L3` 放弃清单入盲区，禁以桩/截图冒充）。**审查轮只取证入报告，禁边审边改码**。

## 2. 自治收尾、汇报与修复闭环
- **审前零分叉自治收尾**（“仅审不改”或判 `Blocked` 时跳过）：进 HITL #4 前，对冷审与试吃抓出的**本轨零取舍确定性缺陷与手尾**（实现 Bug、`0`-caller 死桩、补漏写断言、试吃 `[真 Bug]`），走下方 `Review Fixes` 独立提交收净并冷复验（上限 2 轮，未收敛则回退坏补丁交拍板；试吃 `[真 Bug]` 顺手补 E2E 回归断言）；**严禁借收尾擅改公开契约、`product.md` 品味、`spec.md` 边界、多方案分叉、锁定断言、轨外代码或试吃 `[未定义 UB]`/`[体验摩擦]`**（分叉与 UB 留拍板；轨外单列 `BACKLOG` 候选，已签延后项不重报）。
- **顶置人话 Double-Check**（见 `PROTOCOL.md §4`，同会话降级置顶 `[DEGRADED: same-session review]`）：点明最终结论（`Pass` / `Fail` / `Blocked`；未豁免本轨缺陷/试吃 `[真 Bug]` 或未决分叉必为 `Fail`，`[未定义 UB]` 不阻断 `Pass`）、真实改动、**自治收尾明账**（初审/试吃发现 → 收尾 commit SHA 与修法 → 冷复验结果）、**试吃决策摘要**（若已跑：仅推急需拍板的 `[未定义 UB]`/关键问题 + 完整报告链接）、残留缺陷/分叉数（无写 0）、可复查证据（`HEAD` SHA、命令/退出码、实踩与脱敏产物路径）、未覆盖盲区（按 `PROTOCOL.md §5`，禁静默归零）、归档代谢项及候选可毕业 Skill 名。
- **真假物理分离与硬停顿（HITL #4）**：残留缺陷（带 `file:line` 或反例）、试吃 `[未定义 UB]`、未证实担忧与轨外 `BACKLOG` 候选物理分开。**若判 `Blocked`，置顶标阻断并禁给「放行归档」**（仅给补齐门禁 / 补签 `L3` 放弃清单（`L0`/`L1` 不可豁免）/ 逻辑回滚）；否则输出正文后给处置选项（应用修复 / 仅审不改 / 逻辑回滚 / 放行归档；`Fail` 须先修复、回滚或由人类明示豁免非契约/非门禁项；UB 由人类定性为修 / 入 `journeys.md` / 入 `BACKLOG`）并**立刻停等**——**须在人类审阅本份最新报告后另轮明确放行（审前/修前预授权不生效），此前严禁执行 §3 归档、搬移目录或清空 `.work/`**。
- **「Review Fixes」与豁免留痕**：审前收尾或审后人类拍板修复/撤回/手测反馈，均先独立提交补丁与回归测试（不 `--amend` 前序提交），**复跑门禁并派独立冷 `e2a-verifier` 对照上轮未结清单核验 `<pre_fix_HEAD>..HEAD`、再更新 `plan.md`（`## Phase: Review Fixes` 与 `[checkpoint]`）后，刷新顶置摘要停在 HITL #4 等复测或放行**（禁修完自动进 §3）。人类明示豁免某非阻塞项时，将原因与范围记入 `git notes` 防复报。

## 3. 归档提纯与代谢（须经 HITL #4 明确放行，规则见 `PROTOCOL.md §4`）
1. **回写现实基座**：覆写 `product.md` 现状能力地图（**品味基线仅提议，未经人类编辑或同意绝不自动改**），更新 `tech-stack.md` 真实依赖、状态真相源或边界变化；涉交互变更或定性了 UB 设计预期时更新 `journeys.md`（不塞 `product.md`）。
2. **内外资产分流（Touch-on-Use，不做全仓盘点）**：
   - 本项目有效：派 `librarian.md`（按 `agy-models.md` 选 Gemini 低幻觉档）按概念合入 `knowledge/`，仅刷新/清理本轨触及的 `[Stale?]` 卡与旧 SOP；专有文档 SOP 入 `kratos/guides/` 并挂 `AGENTS.md`（工具闭环入 `.agents/skills/`）；长期脚本从 `.work/tools/` 转正入 `scripts/`，清空 `.work/`。
   - 跨项目通用：人类同意毕业导出时，剥离私有路径与业务假设，提纯为独立 `<name>/SKILL.md`（可参照 `agentic-core` 与 `skill-taste`）输出至指定目录。
3. **账本代谢（ACTIVE 与 BACKLOG）**：按 `PROTOCOL.md §4` 守 `ACTIVE.md` 额度与 **Code Eats Prose**（可机械化规则留待后续微修/下轨转 Linter 或单测再毕业，不在归档提交夹带新代码），并同步代谢 `BACKLOG.md`（删已解决/过期项、按需补记延后的近期非阻塞项）。
4. **搬移提交**：先补齐 `plan.md` 终局区验证摘要（含终局 `[checkpoint]` 及降级时的 `[DEGRADED: same-session review]`），再按 `PROTOCOL.md §4` 将 `kratos/tracks/<id>/` 移入 `kratos/archive/<id>/`、更新 `tracks.md` 与 `archive/index.md`，提交 `chore(kratos): archive '<id>' and distill context`。

## 4. 干净逻辑回滚（按需触发）
- 结合 `git log` 与 `plan.md` `[checkpoint]` 精准锁定提交范围（留意 rebase/merge 与后续依赖）。
- 顶置人话 Double-Check 亮明回退提交、影响文件、未提交改动风险及**目标提交是否已 push 到共享远端**。
- 默认按时间逆序执行非破坏性 `git revert`；仅获人类明确同意且核清远端影响才做破坏性 `reset`。
- 同步还原 `plan.md` / `tracks.md` 并**清除已回滚 Phase 失效的 `[checkpoint]` 与 `[red_lock]`**，复跑已配 `L0` 确认仓库干净。
