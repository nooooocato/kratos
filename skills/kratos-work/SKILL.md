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
- **并行与分档纪律**：同 Phase 文件边界完全正交的 Milestone，在已开启 `/swarm` 或经人类同意启用并过目拍板 `分片/裁判 → 模型×档位` 配表（含各分片「独立红锁 / 低风险直出」分流，已在 HITL #2 拍板则免复问，事后重拆或降级高危分片须人类确认；分档查 `<plugin_dir>/references/agy-models.md`，未获点名禁派 Claude）后，可用 `/swarm`（**须先加载 `<plugin_dir>/references/swarm-scheduler.md`**，执行资源槽隔离、按风险混合红绿波、薄验证写手与单轨 `integrator.md` 合流验证，Coordinator 保持轻量调度不吞大批业务码）或仓外 `git worktree` 并行，存在耦合或仅 1–2 个小项则坚决串行；**一文件一写手、禁止并行写手碰治理文件（`plan.md`/`spec.md`/`tracks.md`/`BACKLOG.md`/`PROTOCOL.md`/`AGENTS.md`）**，退场无论成败清理隔离环境与临时分支（合入前禁 `kill`）。
- **干净上下文透传**：子代理/`/swarm` 写手默认看不到本 Skill，派发 brief 须显式令其先读仓内 `AGENTS.md` 与 `kratos/PROTOCOL.md §4`（TDD/断言锁/精修），并写清目标 spec 锚点、文件所有权白名单、验证边界（`/swarm` 写手附薄验证禁令与分支提交要求）与提交归属。

逐项推进待完成 Milestone（标 `[~]`）：
1. **TDD 与断言锁**：按 `PROTOCOL.md §4` 跑红绿 TDD 并锁定既有断言；前置裁判命令或交互驱动落地可跑后立刻回写 `PROTOCOL.md §5`。
   - **按风险双轨（高危独立红锁 vs 低风险直出）**：核心契约、安全/权限/沙箱、状态机/持久化、公共 API/CLI 或高风险核心交互的 Milestone，仅在存在跨写手共享契约或红测编译依赖新公开边界时先提交极薄骨架，再派 `red-tester.md` 产出静态洁净的真红灯、主线单提 `<red_sha>` 并记 `[red_lock: <7-char-sha>]`（实现写手对锁测只读，争议走 `[TEST_DISPUTE]`，减法/重构口径见 `PROTOCOL.md §4`）；纯展示 UI 表单/弹窗/样式、文案、常量/日志过滤调优或既有测试已覆盖的内部重构跳过独立 `red-tester`，由实现写手自写实现与单测一步到位（`/swarm` 下按 `swarm-scheduler.md §2` 走同 Phase 混合波，低风险正交分片可与高危 `red-tester` 并行起飞）。
   - **交互与调优**：涉及 UI/CLI/API 或有状态交互时，中途缺驱动补前置 Milestone 或上报（禁静默降级、禁进生产依赖/全局安装/埋生产测试后门），并提交覆盖全部新增/改动交互入口的真实 E2E 用例（标准见 `PROTOCOL.md §4`）。纯数值/性能调优切入 `kratos-hillclimb`。
2. **造工具与摩擦破局 → Toolsmith**：缺可复用操控/观测工具（前置驱动、状态快照导出 CLI、边界/异步模拟器），或内部状态靠猜、复现繁琐、**同一故障连修 2 轮未收敛**时，别硬猜补丁，派 `toolsmith.md`（按 `agy-models.md` 配 Gemini 高档；无可执行子代理则自造自测，不改业务码）造工具或探针；跨提交回归可用 `git bisect` 二分，结束须恢复正常分支。若实测证伪 `spec.md` 前提或撞上 `PROTOCOL.md §3` 阈值，带证据升级找人类。
3. **Shape & Fine 减法精修**：绿灯后对照 `product.md` 削防御性废码、拉平嵌套、确认 Zero Bonsai，复跑门禁全绿（`/swarm` 单轨模式下写手先做单分片静态清理，跨分片减法与复验按 `swarm-scheduler.md §2` 在全波绿灯后由单写手收口）。
4. **原子提交**：将代码与 `plan.md`（标 `[x]`）合并为单次提交，验证摘要附 commit 正文或 `git notes`（`/swarm` 单轨模式下由 `integrator` 提交验绿代码波，Coordinator 独立提交 `plan.md` 保持 `inherit` 洁净）。
- **轨外发现不扩 scope**：施工中顺手发现但超出本轨边界的近期缺陷或债，**严禁混入业务 Milestone 提交**（防冲突与 `git revert` 蒸发）；先记在 Phase 交接/报告，由主 Worker 按 `PROTOCOL.md §4` 单独 `chore(kratos)` 提交或归档时落盘 `BACKLOG.md`（满额禁在当前 Track 分支夹带无关 Tiny Bypass 代码）。

## 3. Phase 完结：冷验交接与终局转 Review
1. **中间 Phase**：
   - 派独立干净上下文按 `<plugin_dir>/references/specialists/e2a-verifier.md` 验真（按 `agy-models.md` 选 Gemini 档位且**严禁低于最高写手档位**；`integrator` 不可替代本冷验；将 `plan.md` 中**本轨至今全部 `[red_lock]`** 一并交其跑 `verify_scope.py --locked-from <sha>`；宿主降级口径见 `PROTOCOL.md §4`；`/swarm` 下动态验证占槽期间可按 `swarm-scheduler.md §3` 重叠零构建争抢的纯静态审、下阶段只读 `recon` 或外边界黑盒测试起草，禁抢跑下阶段生产代码；遇 `Fail` 修缺陷最多 2 轮，仍不过或判 `Blocked` 均带证据上报人类校准）；若需大幅返工则追加子 Phase 或封轨另起。
   - 通过后取**最后一次已验代码 commit** 的 7 位 SHA，在 `plan.md` 该 Phase 末补简洁交接快照（改动面 / 接口变化 / 下阶段暗坑）、持久证据锚点（命令/退出码与 1 行摘要）与 `[checkpoint: <sha>]`，单独提交 `plan.md`（**严禁 `--amend` 已验代码 commit**）。默认直接推进下一 Phase，上下文偏重时再提示清屏开新窗。
2. **Final Phase**：
   - 默认直接切入 `kratos-review` 完成全轨冷 6 轴审查并停等人类签字（**严禁自动归档**）。
   - 若本轨签了 `L3` 放弃清单或人类明确要求前置实机手测，则先按中间 Phase 跑完冷验与 `[checkpoint]` 后交付手测（简列变更入口、运行方式与手测重点）；打回 Bug 在 `plan.md` 追加修复项走原子提交、补跑冷验并刷新 `[checkpoint]`，**交还人类复测确认通过（或经其同意合并至 HITL #4 复测）后再切入 `kratos-review`**。
