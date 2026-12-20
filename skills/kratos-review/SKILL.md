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
  - 主线先定位 Track（或指定范围），预跑 `L4` 雷达（若已配置）与 `python <plugin_dir>/scripts/drift_radar.py --repo .`（带 `radar_since_sha` 若有，留意 `[Stale?]` 卡、`BACKLOG.md` 额度与 `PROTOCOL.md §5` 缺口提示）；`verify_scope.py` 由冷审查者亲自按本仓技术栈填参执行，禁由作者热会话预跑喂入；`§5` 门禁阻塞与盲区按 `PROTOCOL.md §5` 门禁契约判定。
  - **若承接自作者热会话（如 `kratos-work` Final Phase），严禁自审**：将全轨 `<track_base>..HEAD`、`spec/plan/product/product-ambitions/tech-stack`、命中 SOP、`L4`/雷达输出、`PROTOCOL.md §5` 及下方 6 轴全文（零作者辩解）整体委托给冷上下文 `e2a-verifier.md`（按 `<plugin_dir>/references/agy-models.md` 配不低于写手的 Gemini 旗舰高档；确无子代理且无法另开冷窗时的降级口径见 `PROTOCOL.md §4`）。
  - 人类新开冷窗调用则当前会话可直接执行。

沿 6 条轴核验：
1. **契约与放弃清单**：必保项、数值预算与外部裁判是否全数实测通过，有无偷跑 `product-ambitions` 或越界实现放弃项。
2. **Zero Bonsai**：有无 `0`-caller 空壳、残留旧路径/兼容垫片或不同步影子状态。
3. **边界与结构健康**：核查 `tech-stack.md` 模块依赖、接口/序列化一致性、重复度与 `L4` 覆盖率/热点。
4. **正确性、并发、资源与安全**：线程所有权、锁/句柄/内存泄漏、异常与重试边界、输入与密钥安全（含核查有无把测试驱动混入生产依赖/打包、在生产码埋测试导出后门，或将未脱敏密钥/PII 写入证据），以及是否遵守已挂专有 SOP。
5. **品味与反代码暗话**：对照 `product.md` 揪出防御性废码、脆 Mock、晦涩缩写、炫技抽象或含糊报错。
6. **外部裁判实跑与反作弊**：确认冷裁判实跑命中门禁、`git diff` 无擅改断言/用例或 `PROTOCOL.md §5`、性能未在重校验层下测得；涉交互改动须按 `e2a-verifier.md` #2 实测覆盖全部入口（已签 `L3` 放弃清单入盲区，禁以桩/截图冒充）。**审查阶段只带证据入报告，严禁私自热修**。

## 2. 汇报、应用修复与豁免留痕
- **顶置人话 Double-Check**（见 `PROTOCOL.md §4`，同会话降级须置顶 `[DEGRADED: same-session review]`）：点明审查结论（`Pass` / `Fail` / `Blocked`）、真实改动、实证缺陷数（无则写 0）、可复查证据摘要（`HEAD` SHA、实跑命令/退出码、交互实踩对照与脱敏产物/日志/截图路径）、未覆盖裁判盲区（按 `PROTOCOL.md §5` 显式呈报，禁静默归零）、归档将删改/代谢项，以及候选可跨项目毕业的通用 Skill 名（同轮一次拍板）。
- **真假物理分离与硬停顿（HITL #4）**：实证缺陷须带 `file:line`、复现反例或失败输出；未证实担忧单列，绝不混入缺陷数。**若结论为 `Blocked`，置顶标阻断并禁给「放行归档」**（仅给补齐门禁 / 补签 `L3` 放弃清单（`L0`/`L1` 不可豁免）/ 逻辑回滚）；否则完整输出正文后给处置选项（应用修复 / 仅审不改 / 逻辑回滚 / 放行归档）并**立刻停等**——**须在人类审阅本份最新报告后另轮明确放行（审前/修前预授权不生效），此前严禁执行 §3 归档、搬移目录或清空 `.work/`**。
- **「应用修复」闭环（含冷审缺陷与人类实测反馈）**：追加 `## Phase: Review Fixes` 原子提交补丁与回归测试，**复跑门禁并对 `<pre_fix_HEAD>..HEAD` 补跑冷 `e2a-verifier` 通过、更新 `plan.md` `[checkpoint]` 后，刷新顶置摘要重新停在 HITL #4 等人类复测或放行**（可多轮，严禁修完自动进 §3）。
- **人类豁免留痕**：人类明示豁免某非阻塞项时，将原因与范围记入 `git notes` 防后续复报。

## 3. 归档提纯与代谢（仅限人类审阅最新报告后明确放行执行，规则见 `PROTOCOL.md §4`）
1. **回写现实基座**：覆写 `product.md` 现状能力地图（**品味基线仅提议，未经人类编辑或同意绝不自动改**），更新 `tech-stack.md` 真实依赖或边界变化。
2. **内外资产分流（Touch-on-Use，不做全仓盘点）**：
   - 本项目有效：派 `librarian.md`（按 `agy-models.md` 选 Gemini 低幻觉档）按概念合入 `knowledge/`，仅刷新/清理本轨触及的 `[Stale?]` 卡与旧 SOP；专有文档 SOP 入 `kratos/guides/` 并挂 `AGENTS.md`（工具闭环入 `.agents/skills/`）；长期脚本从 `.work/tools/` 转正入 `scripts/`，清空 `.work/`。
   - 跨项目通用：人类同意毕业导出时，剥离私有路径与业务假设，提纯为独立 `<name>/SKILL.md`（可参照 `agentic-core` 与 `skill-taste`）输出至指定目录。
3. **账本代谢（ACTIVE 与 BACKLOG）**：按 `PROTOCOL.md §4` 守 `ACTIVE.md` 额度与 **Code Eats Prose**（可机械化规则留待后续微修/下轨转 Linter 或单测再毕业，不在归档提交夹带新代码），并同步代谢 `BACKLOG.md`（删已解决/过期项、按需补记延后的近期非阻塞项）。
4. **搬移提交**：先补齐 `plan.md` 终局区验证摘要（含终局 `[checkpoint]` 及降级时的 `[DEGRADED: same-session review]`），再按 `PROTOCOL.md §4` 将 `kratos/tracks/<id>/` 移入 `kratos/archive/<id>/`、更新 `tracks.md` 与 `archive/index.md`，提交 `chore(kratos): archive '<id>' and distill context`。

## 4. 干净逻辑回滚（按需触发）
- 结合 `git log` 与 `plan.md` `[checkpoint]` 精准锁定提交范围（留意 rebase/merge 与后续依赖）。
- 顶置人话 Double-Check 亮明回退提交、影响文件、未提交改动风险及**目标提交是否已 push 到共享远端**。
- 默认按时间逆序执行非破坏性 `git revert`；仅获人类明确同意且核清远端影响才做破坏性 `reset`。
- 同步还原 `plan.md` / `tracks.md` 并**清除已回滚 Phase 失效的 `[checkpoint]`**，复跑已配 `L0` 确认仓库干净。
