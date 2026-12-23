# Swarm Heterogeneous Scheduler（异构并发与单轨合流调度规范）

> 仅在启用 `/swarm` 时由 Coordinator 按需加载；单会话或 1–2 个强耦合小 Milestone 直接串行，禁为凑并发硬拆。  
> **核心物理法则**：云端 LLM 写/审近乎零本地争抢（宽并发），本地编译/链接/全量测试/E2E 强吃 CPU·RAM·GPU·端口（单轨批处理）；Coordinator 严守轻量调度器定位，禁吞大段业务源码或原始构建日志。

## 1. 三类资源槽与工作区隔离
| 资源槽 | 典型角色与任务 | 并发度 | 工作区与硬边界 |
| :--- | :--- | :--- | :--- |
| **`LLM-IO`** | `coder`、`red-tester`、`skeleton`、文档/配置、只读 `recon`、纯静态审计 | **宽并发**（按正交性、API 限速与合流吞吐自定，不按本机核数硬锁死） | 写手必用 `workspace: "share"`，**一文件一写手**（仅追加型共享注册表/导入清单可预置骨架或声明为 `integrator` 机械拼合白名单），禁碰治理文件（`plan.md`/`spec.md`/`tracks.md`/`BACKLOG.md`/`PROTOCOL.md`/`AGENTS.md`）；纯静态只读审用 `workspace: "inherit"`，禁触发构建或写仓内未忽略路径 |
| **`CPU-Build`** | `integrator`、动态 `e2a-verifier`、`toolsmith`（本机自测）、`L0`–`L4` 门禁 | **硬 1 槽互斥** | 独占 `workspace: "inherit"` 与共享增量缓存；同一时刻严禁 ≥2 个任务并发跑重构建或写 `inherit`（`toolsmith` 落 `scripts/` 等跟踪文件须先由 Coordinator 提交再放行后续任务） |
| **`GPU-Env`** | `playtester`、`toolsmith`（涉端口/渲染）、CDP/Playwright、真机 E2E | **硬 1 槽互斥** | 独占显存/端口/隔离数据目录；与 `CPU-Build` 共享产物或端口时串行，物理隔离才可错开；退场清完后台进程 |

- **主工作区洁净交接**：Coordinator 派发/唤醒 `integrator` 或 `e2a-verifier` 前，须确保 `inherit` 无未提交改动（`plan.md`/`BACKLOG.md` 或 `toolsmith` 跟踪脚本须先独立提交）。
- **安全退场、复用与持久化**：合入或确认废弃后才 `swarm kill` 清理 `share` 写手。`integrator` **同 Phase 内**（`SKELETON_WAVE` → `RED_WAVE` → `GREEN_WAVE`）默认保持 `waiting` 复用以省冷启动（每次唤醒重传全量 `[red_lock]` 与本波白名单，上波配置授权不继承）；单 Phase 连遇 >1 轮 `BOUNCE`、上下文偏重或**跨 Phase 时默认先 `kill` 再以新后缀名（如 `integrator-p2`）另起**（宿主不允许复用已杀名字）。**已完成但暂不合入主干的 `share` 分支**（外环黑盒测试、下阶段预起草、或实证 `BASELINE_FAILURE` / 同波回滚保留的健康分片）须先确认提交留存于共享 `.git` 或持久化为隔离 ref（如 `git fetch <share_dir> <sha>:refs/kratos/staged/<phase>-<slug>`）后再 `kill`，防跨阶段丢稿或豢养僵尸 worker。

## 2. 两层测试放飞、按风险混合红绿波与后置精修
- **外环（可选，Track 级黑盒放飞）**：`spec.md` / `journeys.md` / 公开协议冻结后，可在 Track 启动期放飞起草**与内部签名零耦合**的外边界黑盒测试与 Golden Fixtures。**严禁提前合入主干活跃目录或打 `skip/ignore`**（防前序 Phase 触发 `GUARD_HIT` 或激活时逃出 `locked_tests.py`）；写手完成后按 §1 持久化到隔离 ref 再 `kill`，待目标 Phase `RED_WAVE` 作为**纯新增文件**随 `<red_sha>` 一并合入锁死。
- **内环（默认，Phase 级按风险混合红绿波）**：
  1. **按需极薄骨架（守 Coordinator 轻量）**：仅当本 Phase 存在**跨 ≥2 写手共享的新公开类型/Trait/路由契约**，或**独立 `red-tester` 编译依赖的新公开签名**时，才先单次提交公开接口骨架（仅签名 + `todo!()` 桩 + 共享注册槽位，以及扩展既有契约导致的编译断裂点机械 fail-loud 占位分支；扩展优先增量兼容，确须改旧 `[red_lock]` 才可编译时先由 Coordinator 凭 `[TEST_DISPUTE]` + `git notes` 单提）；单分片私有接口或无共享契约的常规分片**免预写骨架**。**Coordinator 严禁为写骨架亲自通读大批业务源码**——需深度阅读既有代码才能定签名时，派 1 路短命 `skeleton` 写手（`share`）落盘并交 `integrator` 跑 **`SKELETON_WAVE`** 验编译/静态洁净后压合提交 `<skeleton_sha>`，Coordinator 只核接口摘要。
  2. **按风险分流并发起飞（`LLM-IO` 混合波）**：依据 `plan.md` / HITL #2 配表与 `red-tester.md` 统一风险边界，从最新 `HEAD`（含 `<skeleton_sha>` 若有）将本 Phase 正交分片拆为两轨**同步并发**（无需全员硬卡 `RED_WAVE`，禁擅自把高危分片降级跳过红锁）：
     - **高危分片**（核心契约、安全/权限/沙箱、状态机/持久化、公共 API/CLI、高风险核心交互）：派 `red-tester`（`share`）纯写红灯测试；
     - **低风险正交分片**（纯展示 UI 表单/弹窗/样式、文案、常量/日志过滤调优或既有测试已覆盖的内部重构，且与高危分片文件完全正交、单测与未实现 `todo!()` 桩隔离）：**跳过独立 `red-tester`**，直接与本波 `red-tester` 并行派发 `coder`（`share`，自写实现 + 隔离单测一步交工，留待步骤 4 `GREEN_WAVE` 一并合入；严禁触碰高危测试目录与锁测）。
     - 写手仅可跑无锁极速静态检查，**严禁跑重构建/全量 verify**，写完在各自 `share` 分支提交并回传 `分支/SHA + 文件清单`。
  3. **单轨验红锁死（`CPU-Build` 1 槽，仅针对高危分片）**：派/唤醒 `integrator.md`（`inherit`）跑 `RED_WAVE`，单次校验正白名单预检、**静态门禁洁净（无宽泛/无规则名 lint 抑制 + fmt/lint/typecheck/测试目标 clippy `-D warnings`）+ 具名断言真红灯**，压成单次纯测试/夹具**非 merge commit `<red_sha>`**（健康正交分片可 `PARTIAL_PASS` 先锁死解锁下游 `coder`，仅打回故障 `red-tester` 后补第二枚 `<red_sha>`）；Coordinator 核对红灯摘要后落盘 `[red_lock: <7-char-sha>]` 并独立提交 `plan.md`。（若本 Phase 全部为低风险分片，跳过步骤 3 直进步骤 4。）
  4. **高危实现波 + 全 Phase 单轨验绿列车**：基于含 `[red_lock]` 的最新 `HEAD` 派发高危分片 `coder`（`share`，对锁测只读）；连同步骤 2 已完备的低风险正交 `coder` 分支一并交 `integrator` 跑 `GREEN_WAVE` 批合并与单次门禁（`integrator` 用正白名单 `--no-renames` 三点 diff 隔离早分叉分支、`verify_scope.py` 拦截锁测篡改；`PARTIAL_PASS` 落盘前须补跑本波失败及因短路未跑完的其余套件——含前序 Phase 既有已绿 `[red_lock]`、仅排除被打回分片未实现 `[red_lock]`——并附 `[partial-pass: unresolved]`，进 `e2a-verifier` 前须补跑完整 `L0`–`L2`；实证 `BASELINE_FAILURE` 须经清进程回纯净 `<PRE_WAVE>` 保留原参数对照复跑无外部状态副作用的未改动套件确证后，保留健康分支待 Coordinator 修基线再重放）；Coordinator 收 ≤15 行摘要独立提交 `plan.md`（若为 `PARTIAL_PASS` 顺带在 `plan.md` 挂未结标记直至全绿波清除）。
  5. **Phase 绿灯减法精修（`Shape & Fine`）**：全波 `GREEN_WAVE` 全绿后、进 `e2a-verifier` 前，若存在跨分片旧路径退役（Zero Bonsai）或明显冗余，派单写手（`share`）对照 `product.md` 做 1 次减法提交 + 1 次 `integrator` 复验绿灯（Coordinator 不下场大量改业务码）。

## 3. 保守异构流水线重叠与静动拆分（CPU-LLM Pipelining）
- 当本地占 `CPU-Build` / `GPU-Env` 槽跑 Phase $N$ 动态验证、`e2a-verifier` 或 `playtester` 时，Coordinator **可并发派发零构建争抢的 `LLM-IO` 任务**：
  - 针对冻结 `<sha>` 的**纯静态只读代码审校**（如 6 轴中的逻辑/边界/安全/品味/Zero Bonsai）：**不重复跑 `verify_scope.py`**（由动态 `e2a-verifier` 在运行 `L0`–`L4` 构建/测试**之前**的洁净树上单次执行，防生成未忽略产物炸出 `DIRTY_WORKTREE`），报告**仅纯文本回传或写 `.work/` / 会话产物目录**；
  - Phase $N+1$ 的只读 `recon`（提炼下阶段最小骨架与文件所有权摘要，避免 Coordinator 亲自读码）、纯文档，或基于冻结契约的外边界黑盒测试起草（落 `share` 并按 §1 持久化）。
- **三条硬红线**：
  1. **禁抢跑生产码**：Phase $N$ 未通过独立冷 `e2a-verifier` 前，严禁抢跑 Phase $N+1$ 生产代码。
  2. **Join 屏障**：所有并行静/动审查员全部退出前，严禁推进 `inherit` `HEAD` 或写入任何代码/账本文件（防撕裂读与脏树）。
  3. **Fail-Closed 聚合**：静动拆分审查汇总严格 Fail-Closed——任一子裁判判 `Blocked` 即 `Blocked`、任一判 `Fail` 即 `Fail`；热会话 Coordinator **只可机械并集汇总，严禁降级或豁免任何子裁判的 `Fail`**（争议另派冷裁判或交 HITL #4）。

## 4. Coordinator 减负与防踩坑
- **轻量协调**：Coordinator 只管 DAG、调度、监控、文件所有权、账本与人类沟通，**不亲自通读大批业务源码、不吞原始构建日志**；上下文偏重（如跨 Phase 后）主动提示清屏开新窗续推。
- **裁运分离不可打破**：`integrator` 属交付环，**绝不可替代 Phase 末与终局的独立冷 `e2a-verifier`**；合流连打回 2 轮未收敛按 `PROTOCOL.md §3` 唤 `toolsmith` 或触 HITL #3。
- **派工透传必带项**：
  - **全体业务 `/swarm` worker（`monitor`/`narrator` 除外）必注入**：① 凡看板发帖（含完赛、`BLOCKED` 与 `recon` 回执）一律以 **`@coordinator`** 开头；② 互称用反引号，**禁 `@` 他席或 `@all`**。
  - **追加给 `share` 写手**：① 先读 `AGENTS.md` 与 `kratos/PROTOCOL.md §4`（单轨模式口径）；② 本波独占文件所有权白名单（及允许拼合的共享注册表；低风险早分叉 `coder` 额外写明禁碰高危测试目录且单测与未实现 `todo!()` 桩隔离）；③ **薄验证禁令**（禁跑全量 verify/重构建/E2E，交工前在 `share` 分支完成单分片静态清理、提交并回传 `分支/SHA + 改动清单`，发完 `@coordinator` 直接结束本轮待命，禁拿自身 `seq` 调 `swarm_wait`）。
- **游标与防漏读**：`last_seen_seq` 仅随实际消费消息单调递增，**严禁用自身 `add`/`post_message` 返回 `seq` 覆写**；回复用户结束本轮前若仍有在跑 worker（且已注入 `read_board`），先 `read_board` 清在途回执。
- **可选看门狗（覆盖宿主默认）**：短平快交互波与议会免挂 `monitor`；仅在**已显式启用 `/swarm`（已载宿主 `native_swarm`）**的过夜 `/goal` 或跨多 Phase 无人值守长跑且宿主含 `swarm_monitor` 时按需启用，按 `agy-models.md` 优先配轻档覆盖默认继承（缺额默认不挂，除非用户同意继承默认模型），其余遵循宿主 `native_swarm` 规范。
