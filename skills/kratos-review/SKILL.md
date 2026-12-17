---
name: kratos-review
description: >-
  对已完成 Track 或变更范围做 6 轴实证审查、归档提纯（仓内沉淀 + 可迁移 Skill 毕业吐出 + ACTIVE 代谢）或逻辑回滚时使用；
  不用于日常开发推进或新建轨道。
---

# Kratos Review（6 轴首席级实证审查 + 归档提纯与 Skill 毕业出口）

**核心反模式**：用固定模板凑字数提空洞“风格建议”，放过并发/泄漏硬伤，或让项目知识与工具只进不出、越积越臭。

## 1. 6 轴实证审查（彻底裁运分离，严禁作者热会话自审）
- **冷审隔离铁律**：若本轮承接自刚写完代码的作者热会话（如 `kratos-work` Final Phase 直交），**禁止由当前热会话自审第 1–5 轴**——必须将**全部 6 轴审查（全轨 `<track_base>..HEAD` 精确 diff + `spec.md` + `plan.md` + `product.md` + `product-ambitions.md` + `tech-stack.md` + 命中的 `guides/`/`.agents/skills/` SOP + 验证命令，零作者辩解）整体委托给独立干净上下文子代理（按 `<plugin_dir>/references/specialists/e2a-verifier.md`）执行**，由其产出客观审查结论并合入本报告（若系人类新开干净会话直接调用 `kratos-review`，当前会话本身即为冷裁判，可直接执行；若宿主无独立子代理，必须在报告首行显式标 `[同会话降级：未经独立冷审]`）。
- 自动定位活跃/刚完结 Track（或指定 commit 范围），零请示扫 `spec.md`、`plan.md`、`git diff`、`git notes`，**按改动面懒加载对应 `kratos/guides/` 与 `.agents/skills/` 专有 SOP**，刷新已配置的 `L4` 结构/覆盖率雷达，并跑一次 `python <plugin_dir>/scripts/drift_radar.py --repo .`（若 `kratos/tracks.md` 记有 `radar_since_sha` 则附加 `--since-sha <sha>`；`exit 2=STAT_OUTLIER` 非脚本报错；同步留意本轨触及的 `[Stale?]` 知识卡；无脚本则查近 14 天 `git log --oneline`），沿六条轴核验：
1. **契约与放弃清单**：`spec.md` 的必保项、数值预算、外部裁判是否全数实测通过？有没有偷跑 `product-ambitions.md` 或越界实现放弃项？
2. **Zero Bonsai 闭环**：严查 `0`-caller 空架子、未清理的旧路径/兼容垫片、不同步的影子状态。
3. **边界与结构健康**：核查 `tech-stack.md` 模块依赖、序列化/接口一致性、重复度、`L4` 覆盖率与热点，以及 `>=1,000L` 有状态控制器是否未先抽纯求解器就堆新分支（不按行数盲拆纯表/编解码器）。
4. **正确性、并发、资源与安全边界**：严查线程所有权、锁/环形缓冲/句柄/堆外内存泄漏、异常与重试边界、输入与密钥安全，以及是否违反已挂载的语言/工具专有 SOP。
5. **品味与反代码暗话（Shape & Fine）**：对照 `product.md` 品味基线，揪出为了过测硬堆的防御性废码、脆 Mock、晦涩缩写/炫技抽象或含糊报错。
6. **外部裁判实跑与反断言作弊**：确认冷裁判实跑了命中的 `L0`–`L3` 外部命令、核查 `git diff` 无擅自弱化断言或跳过用例，且性能数据绝非在重校验层下测得（若查出实证缺陷，直接带证据写入报告交人类选「应用修复」，严禁私自热修）。

## 2. 防人类呆汇报铁律（不规定死模板，只锁死真假分离与 10 秒可读）
- **顶部先给 3 行人话 Double-Check**：(1) 本次交付真正改了什么；(2) 仍存在的实证缺陷或未验证项（无则明写 0）；(3) 放行后将归档/删改/代谢什么（**若本轨产出了可跨项目复用的通用工具或避坑 SOP，直接在此并列标出候选毕业 Skill 名称，供人类同轮一次拍板，免多一轮打断**）。
- **实证缺陷**与**未证实担忧**物理分开：每条缺陷必须给出精确 `file:line`、可复现反例/失败输出或实测指标；没有证据的猜想绝不混进缺陷数。
- **先见正文再问处置**：完整输出结论后，在末尾给简短编号选项（应用修复 / 仅审不改 / 逻辑回滚 / 放行归档与提纯 [含可选毕业导出 Skill]），不弹同轮遮挡弹窗。

## 3. 归档反向提纯、内外资产分流与代谢（HITL #4 收口）
人类签字放行后，归档**禁止只做文件夹搬家**，必须一次走完四步提纯：
1. **回写现实基座**：同步覆写更新 `kratos/product.md` 现状能力地图（已落地项升为 `[Live]`，**严禁按 Track 流水账追加**；审查中发现的新审美偏好仅可向人类提议，**未经人类编辑或明确同意严禁模型自动增删/压缩品味基线**）与 `kratos/tech-stack.md`（依赖或机器难检边界变化）。
2. **知识、SOP 与工具的内外分流（Touch-on-Use，禁全仓盘点）**：
   - **仅本项目有效**：领域实证派 `<plugin_dir>/references/specialists/librarian.md` 按领域概念合并入 `kratos/knowledge/`（可带 `anchors: [path]`）；**仅刷新或清理本轨实际触及的 `[Stale?]` 知识卡与旧 SOP，严禁借 Review 做全仓盘点**。项目专属纯文档语言/发版/排障 SOP 写入 `kratos/guides/<topic>.md` 并**同步在 `AGENTS.md` 挂一行路径与触发时机**（带脚本的宿主自动发现工具闭环放 `.agents/skills/`）；`.work/tools/`（及 Toolsmith 标明的测试辅助脚本）中有长期价值的转正移入仓库 `scripts/`，其余清理并清空仓库根 `.work/`。
   - **跨项目通用（毕业吐出出口）**：若人类在 HITL #4 一并同意将候选通用工具 CLI / 排障 SOP 毕业导出，剥离本项目私有路径与业务假设，提纯为独立 `<name>/SKILL.md`（可附零依赖脚本；若已安装 `agentic-core` 与 `skill-taste` 则直接参照其标准，否则守“短利无废话 + 零私有假设 + 干净上下文冷测”）输出到人类指定目录（如 `~/.gemini/config/skills/` 或独立仓库）。
3. **决策三态代谢（`ACTIVE.md` 硬上限 `<= 15` + Code Eats Prose）**：新形成的跨轨长期契约按需补录；若某条 `ACTIVE.md` 规则反复被踩且可机械检查，优先转成 Linter 规则或架构单测再毕业；**已被测试/CI 100% 机械拦截且报错自解释的规则直接从 `ACTIVE.md` 移出并以 `decisions/archive/GRADUATED-<slug>.md` 归档，不再复读抄进 `AGENTS.md`/`tech-stack.md`**（仅机器难检的跨模块约定才落 `tech-stack.md`）；自然过期或被覆盖但非死胡同的条目**直接从 `ACTIVE.md` 删除**（Git 留痕，不占归档表）；仅**实证证伪的死胡同**归档为 `decisions/archive/REJECTED-<slug>.md`（`#` 标题含机制关键词）防回摆；超上限无过期的合并同类项压缩。
4. **搬移与提交（含废弃轨收口）**：将 `kratos/tracks/<id>/` 移入 `kratos/archive/<id>/`（若系中途废弃轨，跳过 `product.md` 升 Live，仅补 `REJECTED-` 归档并清空 `.work/`），**从 `kratos/tracks.md` 移除该行并在 L2 `kratos/archive/index.md` 补 1 行**，单次提交 `chore(kratos): archive '<id>' and distill context`。

## 4. 干净逻辑回滚（按需触发）
当人类选择回滚某 Milestone/Phase/Track 时：先用 `git log` 与 `plan.md` `[checkpoint]` 精确定位提交，**顶部先给 3 行防呆确认（将回退哪些提交、影响哪些文件、是否会丢未提交改动）**，确认方式（`git revert` 保留历史优先，仅明确同意才做破坏性 reset）后执行，同步还原 `plan.md` / `tracks.md` 状态并复跑 `L0` 确认仓库干净。
