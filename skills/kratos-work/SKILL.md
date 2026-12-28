---
name: kratos-work
description: >-
  按活跃 Track 的 spec.md 与 plan.md 自治推进开发、触发盘中工具匠、做绿灯减法精修与 Phase E2A 验真时使用；
  不用于初始化仓库或新建 Track。
---

# Kratos Work（自治闭环 + 摩擦工具匠 + 品味精修）

在清晰护栏内充分释放执行自治力；只在真撞墙、绕圈或终局验收时打断人类。

## 1. 渐进开工
- 按 `PROTOCOL.md §1` 加载 L0、活跃轨 `spec.md`/`plan.md`（从起始锚点与上阶段快照切入）、`tech-stack.md` 与命中知识卡/SOP；若 `tracks.md` 仍为 `[ ]`，顺手改 `[~]` 随首提交落盘。
- 新会话续推时先按 `PROTOCOL.md §4` 简短回显当前进度与核心底线，**回显后直接开工，不停等回复**。
- **起跑线非只读牢笼**：起始锚点仅省去盲扫并标明禁改区，遇报错追根因允许按需读表外调用链，不靠猜 API。

## 2. 里程碑自治内循环
<!-- Provisional: <3正交分片默认串行委派、>=3进/swarm限每波2-4片；跑满3条真轨若准入/swarm并发仍<1.4x重审施工栈 -->
- **并行与分档纪律**：
  - **默认串行委派**：`<3` 个正交分片或存在强耦合时，按下方逐项 Milestone 串行推进（可派独立 `invoke_subagent` 在 `inherit` 自跑本仓门禁，消除盲写回环；主线验收前核 `verify_scope.py` 与洁净树）。
  - **`/swarm` 准入与波次粒度**：仅当本 Phase 含 `>=3` 个文件正交分片且获人类同意过目 `分片/裁判 → 档位` 及红锁分流表（HITL #2 已拍板免复问，**降级高危分片须人类确认**；分档查 `agy-models.md`）时，加载 `swarm-scheduler.md` 走 **Phase 级单波合流**（每波建议 2–4 片、`>=5` 按 DAG 切子波；**禁沿下方 Milestone 循环碎拆多轮同步波**）。一文件一写手、禁并行写手碰治理文件，合入前禁 `kill`。
- **干净上下文透传**：子代理/`/swarm` 写手不继承本 Skill 或 `rules/`，brief 须展开 `<plugin_dir>` 为绝对路径并列明 spec 锚点、文件白名单、锁测只读、验证与提交归属（`/swarm` `share` 写手读仓根 `AGENTS.md` 遵 `swarm-scheduler.md §4`；串行写手读 `AGENTS.md` 与 `kratos/PROTOCOL.md §4`）。

逐项推进待完成 Milestone（标 `[~]`）：
1. **TDD 与断言锁**：按 `PROTOCOL.md §4` 跑红绿 TDD 并锁定既有断言；前置裁判命令或交互驱动落地可跑后立刻回写 `PROTOCOL.md §5`。
   - **高危独立红锁**：核心契约、安全/权限/沙箱、状态机/持久化、公共 API/CLI 或高危核心交互，必要时先单提极薄骨架（含共享注册槽），再派 `red-tester.md` 产出静态洁净的真红灯、单提纯测试 `<red_sha>`，随后由**主线**在 `plan.md` 单独记 `[red_lock: <7-char-sha>]`（实现写手对锁测只读，争议走 `[TEST_DISPUTE]`）。
   - **低风险直出**：纯展示 UI/样式、文案、常量/日志调优或既有测试覆盖的内部重构跳过独立 `red-tester`，由写手一步完成实现与单测（`/swarm` 下按 `swarm-scheduler.md §2` 与高危 `red-tester` 并行起飞）。
   - **交互与调优**：涉 UI/CLI/API 或有状态交互时，缺驱动补前置 Milestone 或上报（禁静默降级/进生产依赖/埋后门），并提交覆盖全部入口的真实 E2E。纯数值/性能调优切入 `kratos-hillclimb`。
2. **造工具与摩擦破局 → Toolsmith**：缺可复用操控/观测工具、内部状态靠猜或**同一故障连修 2 轮未收敛**时，停猜补丁，派 `toolsmith.md`（按 `agy-models.md` 选 Judge 档；无子代理则自造自测不改业务码）造探针或脚手架；跨提交回归可用 `git bisect`（结束须恢复正常分支）。实测证伪 `spec.md` 或撞上 `PROTOCOL.md §3` 阈值时带证据升级找人类。
3. **Shape & Fine 减法精修**：绿灯后对照 `product.md` 削防御废码、拉平嵌套、确认 Zero Bonsai 并复跑门禁（`/swarm` 写手在分片提交前自清，不另起独立精修波）。
4. **原子提交**：代码与 `plan.md`（标 `[x]`）合一提交，验证摘要附正文或 `git notes`（`/swarm` 下由 `integrator` 提交代码波，Coordinator 独立提交 `plan.md`）。
- **轨外发现不扩 scope**：施工中顺手发现的轨外缺陷/债**禁混入业务提交**，先记在交接/报告，由主线单独 `chore(kratos)` 提交或归档时落盘 `BACKLOG.md`（满额禁在当前 Track 分支夹带无关 Tiny Bypass 代码）。

## 3. Phase 完结：冷验交接与终局转 Review
1. **中间 Phase**：
   - 派独立冷 `e2a-verifier.md` 验真（按 `agy-models.md` 选 Judge 档，**禁轻档，触核心/安全/协议升顶档**；`integrator` 不可替代本冷验；传绝对脚本路径与 `plan.md` 跑 `verify_scope.py --locks-from-plan <plan.md>`；降级口径见 `PROTOCOL.md §4`）。
   - `/swarm` 重 Phase 优先按 `swarm-scheduler.md §3` **静动并行冷验**（静态冷审席 `LLM-IO` + 动态验真席 `CPU-Build`/`GPU-Env`，Join 后 Fail-Closed 聚合），可顺手重叠下阶段只读 `recon` 或外边界黑盒测试起草，**禁抢跑下阶段生产码**；遇 `Fail` 最多修 2 轮，仍不过或判 `Blocked` 带证据上报人类（若需大幅返工则追加子 Phase 或封轨另起）。
   - 通过后取**最后一次已验代码 commit** 的 7 位 SHA，在 `plan.md` 补交接快照、持久证据锚点与 `[checkpoint: <sha>]` 并单独提交 `plan.md`（**严禁 `--amend` 已验代码 commit**）。默认推进下一 Phase，上下文偏重时提示清屏开新窗。
2. **Final Phase**：
   - 默认直接切入 `kratos-review` 完成全轨冷 6 轴审查并停等人类签字（**严禁自动归档**）。
   - 若本轨签了 `L3` 放弃清单或要求前置手测，先按中间 Phase 跑完冷验与 `[checkpoint]` 交人类手测；打回 Bug 在 `plan.md` 追加修复项走原子提交、补冷验刷新 `[checkpoint]`，**复测确认（或经同意合并至 HITL #4）后再切入 `kratos-review`**。
