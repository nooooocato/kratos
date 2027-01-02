---
name: kratos-work
description: >-
  按活跃 Track 的 spec.md 与 plan.md 自治推进开发、触发盘中工具匠、做绿灯减法精修与 Phase E2A 验真时使用；
  不用于初始化仓库或新建 Track。
---

# Kratos Work（自治闭环 + 摩擦工具匠 + 品味精修）

在清晰护栏内充分释放执行自治力；只在真撞墙、绕圈或终局验收时打断人类。

## 1. 渐进开工
- 按 `PROTOCOL.md §1` 加载 L0、活跃轨 `spec.md`/`plan.md`（从起始锚点与上阶段快照切入）、`tech-stack.md` 与命中知识卡/SOP；
  若 `tracks.md` 仍为 `[ ]`，顺手改 `[~]` 随首提交落盘。
- 新会话续推时先按 `PROTOCOL.md §4` 简短回显当前进度与核心底线，**回显后直接开工，不停等回复**。
- **起跑线非只读牢笼**：起始锚点仅省去盲扫并标明禁改区，遇报错追根因允许按需读表外调用链，不靠猜 API。

## 2. 里程碑自治内循环
- **并行与分档纪律**：
  - **Phase 级单主热执行（默认写码，保 MCP 与热缓存）**：过夜多轨 `/goal` 读 `<plugin_dir>/references/overnight-goal.md`。高危契约须由主控在 Phase 入口派冷 `red-tester` 落 `<red_sha>` 并单提 `plan.md` `[red_lock]`；**Phase 末交冷 `e2a-verifier` 收口**（零改验章/门禁时按 `e2a-verifier.md §3` 验章仅免重跑已覆层）。
    - **清晰规格 / 常规 Phase**：主控（`Judge 常规`）不按 Milestone 碎拆，一次派 **1 个** `invoke_subagent`（`self`、`Workspace="inherit"`、`Fast 默认`；跨 `>=3` 模块用 `Fast 深度`，继承 `agy-fast` MCP）连写完整个 Phase 并原子提交，收 `<=10` 行回执，**禁二级套娃**；同错连卡 2 轮保已绿提交、仅弃脏改动，先核 `toolsmith` 再升 `Judge 常规` 接管（禁跨模型指导）。
    - **高耦合 / 核心 / 疑难或 `<=2` 文件小 Phase**：主控（`Judge 常规`）**直接热缓存写完**。
  - **`/swarm` 准入（读宽并行、写默认单轨）**：`/swarm` 主场为只读并行扇出（`recon`/冷审/红白）；**写码默认不启 `/swarm`**。仅同 Phase 含 `>=2` 物理隔离栈（零共享构建锁；跨栈契约先 `SKELETON_WAVE`）且人类过目分档及红锁表后（HITL-2 已签免复问；**新窗沿用 `plan.md` `## 路由约定`（不低于 `agy-models.md` 下限，禁无证据将 `Fast` 升 `Judge`）**，免 `[red_lock]` 或降级高危须确认），才读 `swarm-scheduler.md` 开 `share` 单波合流（一文件一写手、禁碰治理、合入前禁 `kill`）。同仓并行两功能用双 Worktree（`<plugin_dir>/docs/dual-branch-sop.md`）。
- **干净上下文透传**：子代理/`/swarm` 写手不继承本 Skill 或 `rules/`，brief 须展开 `<plugin_dir>` 为绝对路径并列明 spec 锚点、文件白名单、锁测只读、快检与提交归属
  （`/swarm` `share` 写手读仓根 `AGENTS.md` 遵 `swarm-scheduler.md §4`；串行写手读 `AGENTS.md` 与 `kratos/PROTOCOL.md §4`）。

逐项推进待完成 Milestone（标 `[~]`）：
1. **TDD 与断言锁**：按 `PROTOCOL.md §4` 跑红绿 TDD 并锁定既有断言；前置裁判命令或交互驱动落地可跑后立刻回写 `PROTOCOL.md §5`。
   - **高危独立红锁**：核心契约、安全/权限/沙箱、状态机/持久化、公共 API/CLI 或高危交互，必要时先单提极薄骨架（含共享注册槽），
     再派 `red-tester.md` 产出静态洁净的真红灯、单提纯测试 `<red_sha>`，由**主线**在 `plan.md` 记 `[red_lock: <7-char-sha>]`（实现期只读，争议走 `[TEST_DISPUTE]`）。
   - **低风险直出**：纯展示 UI/样式、文案、常量/日志调优或既有测试覆盖的内部重构跳过独立 `red-tester`，由写手一步完成实现与单测（`/swarm` 下与高危红测并行起飞）。
   - **交互与调优**：涉交互缺驱动补前置 Milestone 或上报（禁静默降级/进生产依赖/埋后门），并提交覆盖全入口的真实 E2E。纯数值/性能调优切入 `kratos-hillclimb`。
2. **造工具与摩擦破局 → Toolsmith**：缺可复用操控/观测工具、内部状态靠猜或**同一故障连修 2 轮未收敛（或同 Milestone 连 2 轮无新洁净提交）**时，停猜补丁，
   派 `toolsmith.md`（Judge 档；无子代理自造自测不改业务码）造探针或脚手架；跨提交回归可用 `git bisect`（结束恢复分支）。证伪 `spec.md` 或撞 `PROTOCOL.md §3` 阈值带证据找人类。
3. **Shape & Fine 减法精修**：绿灯后对照 `product.md` 削废码、拉平嵌套、确认 Zero Bonsai 并跑受影响模块快检（`/swarm` 写手分片提交前自清，不另起精修波）。
4. **原子提交**：代码与 `plan.md`（标 `[x]`）合一提交，摘要附正文或 `git notes`（`/swarm` 由 `integrator` 提交代码波，Coordinator 独立提交 `plan.md`）。
- **轨外发现不扩 scope**：顺手发现的轨外缺陷/债**禁混入业务提交**，先记交接，由主线单独 `chore(kratos)` 提交或归档落盘 `BACKLOG.md`（满额禁夹带无关 Tiny Bypass）。

## 3. Phase 完结：冷验交接与终局转 Review
1. **中间 Phase**：
   - 派独立冷 `e2a-verifier.md` 验真（按 `agy-models.md` 选档——非高危且写手为 Fast 档的中间 Phase 用 `Fast 深度`，其余中间 Phase 与终局升 `Judge` 档；`integrator` 不可替代；传绝对脚本路径与 `plan.md` 跑 `verify_scope.py --locks-from-plan <plan.md>`；降级见 `PROTOCOL.md §4`）。
   - `/swarm` 重 Phase 按 `swarm-scheduler.md §3` 静动并行冷验，可重叠下阶段只读 `recon` 或外边界黑盒测试起草，**禁抢跑下阶段生产码**；
     遇 `Fail` 最多修 2 轮，仍不过或 `Blocked` 带证据上报人类（大幅返工追加子 Phase 或封轨另起）。
   - 通过后取**最后已验代码 commit** 的 7 位 SHA，在 `plan.md` 补交接快照、证据锚点与 `[checkpoint: <sha>]` 并单独提交 `plan.md`（**严禁 `--amend` 已验代码 commit**）。默认推进下一 Phase（高上下文仅作 UI 成本提示，不停等、不阻断 `/goal`）。
2. **Final Phase**：
   - 默认直接切入 `kratos-review` 完成全轨冷 6 轴审并停等人类签字（**严禁自动归档**）。
   - 若签了 `L3` 放弃清单或要求前置手测，先过中间 Phase 冷验与 `[checkpoint]`，并按 `PROTOCOL.md §4.4` 派零源码只读 `Fast 默认`（喂 `spec.md`/豁免、`journeys.md`、冷验盲区与入口，重测按需刷新）落盘 `manual-verify-<track_id>.md` 后交人类手测（过夜 `/goal` 按 `overnight-goal.md` 停泊）；
    打回 Bug 在 `plan.md` 追加修复项走原子提交并刷新 `[checkpoint]`，**复测确认（或经同意合并至 HITL-4）后再切入 `kratos-review`**。
