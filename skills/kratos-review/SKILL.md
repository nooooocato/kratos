---
name: kratos-review
description: >-
  对已完成 Track 或变更范围做 6 轴实证审查、归档提纯（仓内沉淀 + 可迁移 Skill 毕业吐出 + ACTIVE 代谢）或逻辑回滚时使用；
  不用于日常开发推进或新建轨道。
---

# Kratos Review（6 轴实证审查 + 归档提纯与逻辑回滚）

**核心反模式**：用固定模板凑风格建议、放过并发/泄漏硬伤、在 HITL #4 用术语指标墙盖过人话拍板层、在 `Review Fixes` 跳过先红后绿直接改码，或让知识与工具只增不减。

## 1. 6 轴实证审查（裁运分离）
- **范围分流**：彻底废弃轨跳过 6 轴代码审查，但仍经 §2 核查是否先回滚并获人类确认放行，随后按 §3 清理移档（跳过 §3.1 现状回写）；`Superseded` 替代轨仅冷审保留在主干的已交付提交。
- **冷审隔离**：
  - 主线定位 Track（或指定变更范围），预跑 `L4` 雷达（若已配）与 `python -B <plugin_dir>/scripts/drift_radar.py --repo .`（有 `radar_since_sha` 则带上）；`verify_scope.py`（有活跃 Track 时带 `--locks-from-plan <plan.md>`）由冷审亲自执行（禁热会话代跑），门禁阻塞与盲区按 `PROTOCOL.md §5` 判定。
  - **承接作者热会话时严禁自审**：将全轨 `<track_base>..HEAD`、`spec/plan/product/product-ambitions/tech-stack`、命中 SOP、`L4`/雷达输出、`PROTOCOL.md §5` 及下方 6 轴全文（零作者辩解，脚本路径展开为绝对路径）委托给冷 `e2a-verifier.md`（按 `agy-models.md` 分档；降级口径见 `PROTOCOL.md §4`）。新开冷窗调用可直接执行。
  - **黑盒试吃与静动并行冷验（重轨默认推荐）**：涉用户可见交互且 `L0`–`L3` 已绿（非“仅审不改”或无活跃轨只读审查）时，经独立 `invoke_subagent` 派**零源码 `playtester.md`**（**禁入编码/审校 `/swarm` 看板**；活跃 Track 缺工具最多派 1 轮 `toolsmith.md` 落 `.work/tools/`，无活跃轨或仍缺记 `SKIPPED` 入盲区；端口/锁冲突则在门禁后串行），仅收纯文本摘要与路径。`/swarm` 重轨按 `swarm-scheduler.md §3` 在冻结 `<green_sha>` 上**同轮并派静态 6 轴/安全冷审席（`LLM-IO`，只读 `inherit`）+ 动态 `verify_scope`/`L0`–`L3` 席（`CPU-Build`，复用主线预跑 `L4`，锁测修改/断言下降红旗叠加 `spec.md` 变更必报 `[CONTRACT_MUTATION]`）**，与独立 `playtester` Join 后**严格 Fail-Closed 聚合**（热会话禁降级豁免）。

沿 6 条轴核验：
1. **契约与放弃清单**：必保项、数值预算与外部裁判全数实测通过，无偷跑 `product-ambitions` 或越界实现放弃项。
2. **Zero Bonsai**：无 `0`-caller 空壳、残留旧路径/兼容垫片或不同步影子状态。
3. **边界与结构健康**：核查 `tech-stack.md` 模块依赖、接口/序列化一致性、重复度与 `L4` 覆盖率/热点。
4. **正确性、并发、资源与安全**：线程所有权、锁/句柄/内存泄漏、异常与重试边界、输入与密钥安全（禁测试驱动/后门混入生产或证据未脱敏）及专有 SOP 遵循度。
5. **品味与反代码暗话**：对照 `product.md` 揪出防御废码、脆 Mock、晦涩缩写、炫技抽象或含糊报错。
6. **外部裁判实跑与反作弊**：确认冷裁判实跑命中门禁、`git diff` 无擅改断言或 `PROTOCOL.md §5`、性能未在重校验层下测得；涉交互按 `e2a-verifier.md §3.2` 实测覆盖全部入口。**审查轮只取证入报告，禁边审边改码**。

## 2. 自治收尾、汇报与修复闭环
- **审前零分叉自治收尾**（**仅限活跃 Track Final Phase**；无活跃 Track 的独立 PR/变更范围审查默认**严格只读**，除非人类明示顺手修；“仅审不改”或 `Blocked` 跳过）：进 HITL #4 前，对冷审/试吃抓出的**本轨零取舍确定性手尾**（实现 Bug、`0`-caller 死桩、漏写断言、试吃 `[真 Bug]`），走 `Review Fixes` 独立提交收净并冷复验（上限 2 轮，未收敛回退交拍板；`[真 Bug]` 补 E2E 断言）；**禁改契约、`product.md` 品味、`spec.md` 边界、多方案分叉、锁测、轨外码或 `[未定义 UB]`/`[体验摩擦]`**。
- **两层汇报（顶层人话拍板面 + 下沉审计附录）**：存在同会话降级一律置顶 `[DEGRADED: same-session review]` / `[DEGRADED: same-session red tests]`；`HEAD` SHA、退出码、内部字段与详报路径统一下沉附录。
  - **顶层 · 人话拍板面（10 秒看懂并拍板）**：
    1. **大白话结论与变化**：标明 `Pass` / `Fail` / `Blocked`（未豁免缺陷、试吃 `[真 Bug]`、未决分叉或 `[CONTRACT_MUTATION]` 必为 `Fail`；仅未约定 `[未定义 UB]`/`[体验摩擦]` 不阻断 `Pass`，含未拍板项标 `Pass（含 N 项待拍板）`），概括变了什么、删/放弃了什么、收尾顺手修了什么。
    2. **按性质拆开的拍板清单**（物理分开，不混谈不藏进链接）：
       - **残留缺陷 / 阻断项**（无写 0；若有，人话讲清坏在哪与卡点）；
       - **契约与锁测变更核对**（报 `[CONTRACT_MUTATION]` 时必显：并列 `spec.md` 改前→改后与受影响 `[red_lock]`，未经亲核禁归档）；
       - **待拍板项（设计分叉 / 试吃 `[未定义 UB]`）**：用真实操作场景讲清前因后果、各选项真实代价与直率推荐（少甩路径缩写；`[未定义 UB]` 供人类定性为「修 / 入 `journeys.md` / 入 `BACKLOG` / 忽略」）；
       - **试吃 `[体验摩擦]`**（若有）：单列几条人话观察，明示非 Bug，供定「现在修 / 记 `BACKLOG` / 不管」；
       - **实话盲区与未证实担忧**：按 `PROTOCOL.md §5` 呈报；**涉用户可见交互却未跑 `playtester` 一律写入此处并附 1 句原因**。
    3. **省事回复示范与处置选项**：给 1–2 句最省事的回复示例（含待拍板项或 `[CONTRACT_MUTATION]` 时，示范句须显式含表态/确认，禁给裸「放行归档」）并亮明处置选项。
  - **下沉 · 审计附录**：全轨门禁与冷验总览、**自治收尾明账**（发现→commit SHA→冷复验）、可复查证据（`HEAD` SHA、命令/退出码、脱敏产物路径）、残留缺陷 `file:line`、轨外 `BACKLOG` 候选、归档代谢项与候选毕业 Skill 名。
- **硬停顿（HITL #4）**：
  - 判 `Blocked` 时置顶标阻断并**禁给「放行归档」**，仅给：补齐门禁 / 补签 `L3` 放弃清单（`L0`/`L1` 不可豁免）/ 逻辑回滚。
  - 其余给出处置选项（活跃 Track 给：按拍板补修再验 / 仅审不改 / 逻辑回滚 / 放行归档；**无活跃 Track 仅给：按拍板补修再验 / 仅汇报结束，禁列「放行归档」**；`Fail` 须修、回滚或由人类明示豁免非契约/非门禁项；`[CONTRACT_MUTATION]` 须人类逐条亲核）并**立刻停等**——**须人类审阅本最新报告后另轮明确放行（预授权无效），此前禁执行 §3 归档或清 `.work/`**。
- **「Review Fixes」TDD 纪律、大改分流与冷复验重停**：
  - **先红后绿修补**：涉业务行为、契约、权限、状态机或可测交互，**须先写失败复现/契约测试实跑见红再改码转绿**，在 commit 正文或 `plan.md`（有 Track 时）留红灯命令与 1 行摘要（仅不影响交互可达性、操作语义与契约输出的纯视觉/措辞/注释微调豁免；涉高危契约/安全/持久化改动单提 `[red_lock]`；**模糊反馈不得直接弱化 `spec.md` 或动 `[red_lock]`**，仅人类明确改契约时同步改 `spec.md` 走 `[TEST_DISPUTE]` 触发 `[CONTRACT_MUTATION]`），独立提交不 `--amend`。
  - **大改防偷渡**：超出原 `spec.md` 边界的大改默认建议先归档再开短 Track；属**原 `spec.md` 欠账**严禁正常完结归档（追加正式 Phase 切回 `kratos-work`，或开接棒轨标 `Superseded` 结转且 `product.md` 禁写未达标能力，或人类签字削范围）。审后修复**累计 `> 2` 轮**或达跨模块重构体量强制回流。
  - **冷复验重停**：`Review Fixes` 中**`fixer` 仅跑目标复现与受影响模块快检**，全量权威门禁由本轮独立冷 `e2a-verifier` 单跑 1 次（核 `<pre_fix_HEAD>..HEAD`）；中间修复轮**免重跑 `L4` 覆盖率**（纯单栈且零共享协议/配置/锁文件改动时允许该栈增量复验），**但多轮/触核心结构及 Final HITL #4 放行前末轮须由冷 `e2a-verifier` 核对累计 `<first_review_HEAD>..HEAD` 并亲跑 1 次全栈 `L0`–`L3`**（涉关键交互补跑黑盒试吃），更新 `plan.md` 后**刷新报告停在 HITL #4 等放行**；人类豁免项记入 `git notes`。

## 3. 归档提纯与代谢（仅限活跃 Track，无活跃轨跳过；须经 HITL #4 明确放行，规则见 `PROTOCOL.md §4`）
1. **回写现实基座**：产品能力或技术栈有实质变化时覆写 `product.md` 现状地图（**品味基线仅限人类编辑**）与 `tech-stack.md`（**无能力与技术栈变化时免覆写**）；涉交互变更或定性 UB 时更新 `journeys.md`。
2. **内外资产分流（Touch-on-Use，不做全仓盘点）**：
   - 本项目有效：派 `librarian.md`（按 `agy-models.md` 选低幻觉档）合入 `knowledge/`，仅刷新本轨触及的 `[Stale?]` 卡与旧 SOP；专有文档 SOP 入 `kratos/guides/` 挂 `AGENTS.md`（工具闭环入 `.agents/skills/`）；长期脚本从 `.work/tools/` 转正入 `scripts/`，清空 `.work/`。
   - 跨项目通用：人类同意毕业导出时，剥离私有假设提纯为独立 `<name>/SKILL.md`（参照 `agentic-core` 与 `skill-taste`）。
3. **账本代谢**：按 `PROTOCOL.md §4` 守 `ACTIVE.md` 额度与 **Code Eats Prose**（机械化规则留待后续转 CI 再毕业，不在归档夹带业务码），并代谢 `BACKLOG.md`（删已解/过期项、补记近期延后项）。
4. **搬移提交**：补齐 `plan.md` 终局摘要（含 `[checkpoint]` 与降级标签），移入 `kratos/archive/<id>/`、更新 `tracks.md` 与 `archive/index.md`，提交 `chore(kratos): archive '<id>' and distill context`。归档后严守「1 重轨 = 1 新鲜 Root 会话」，禁止在上下文已重的同窗开新轨（即便过夜 `/goal` 亦须按轨切新窗防缓存断崖）。

## 4. 干净逻辑回滚（按需触发）
- 结合 `git log` 与 `plan.md` `[checkpoint]` 精准锁定提交范围（留意 rebase/merge 与后续依赖）。
- 顶置人话 Double-Check 亮明回退提交、影响文件、未提交改动风险及**目标提交是否已 push 到共享远端**。
- 默认按时间逆序执行非破坏性 `git revert`；仅获人类明确同意且核清远端影响才做破坏性 `reset`。
- 同步还原 `plan.md`/`tracks.md` 并**清除失效 `[checkpoint]` 与 `[red_lock]`**，复跑已配 `L0` 确认仓库干净。
