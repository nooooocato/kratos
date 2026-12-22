# Swarm Heterogeneous Scheduler（异构并发与单轨合流调度规范）

> 仅在启用 `/swarm` 时由 Coordinator 按需加载；单会话或 1–2 个强耦合小 Milestone 直接串行，禁为凑并发硬拆。  
> **核心物理法则**：云端 LLM 写/审近乎零本地争抢（宽并发），本地编译/链接/全量测试/E2E 强吃 CPU·RAM·GPU·端口（单轨批处理）；Coordinator 退回轻量调度器，防重复构建与上下文膨胀。

## 1. 三类资源槽与工作区隔离
| 资源槽 | 典型角色与任务 | 并发度 | 工作区与硬边界 |
| :--- | :--- | :--- | :--- |
| **`LLM-IO`** | `coder`、`red-tester`、文档/配置、只读 `recon`、纯静态审计 | **宽并发**（按正交性、API 限速与合流吞吐自定，不按本机核数硬锁死） | 写手必用 `workspace: "share"`，**一文件一写手**（仅追加型共享注册表/导入清单可预置骨架或声明为 `integrator` 机械拼合白名单），禁碰 `plan.md`/`BACKLOG.md`；纯静态只读审用 `workspace: "inherit"`，禁触发构建或写仓内未忽略路径 |
| **`CPU-Build`** | `integrator`、动态 `e2a-verifier`、`toolsmith`（本机自测）、`L0`–`L4` 门禁 | **硬 1 槽互斥** | 独占 `workspace: "inherit"` 与共享增量缓存；同一时刻严禁 ≥2 个任务并发跑重构建或写 `inherit`（`toolsmith` 落 `scripts/` 等跟踪文件须先由 Coordinator 提交再放行后续任务） |
| **`GPU-Env`** | `playtester`、`toolsmith`（涉端口/渲染）、CDP/Playwright、真机 E2E | **硬 1 槽互斥** | 独占显存/端口/隔离数据目录；与 `CPU-Build` 共享产物或端口时串行，物理隔离才可错开；退场清完后台进程 |

- **主工作区洁净交接**：Coordinator 派发 `integrator` 或 `e2a-verifier` 前，须确保 `inherit` 无未提交改动（`plan.md`/`BACKLOG.md` 或 `toolsmith` 跟踪脚本须先独立提交）。
- **安全退场与持久化**：合入或确认废弃后才 `swarm kill` 清理 `share` 写手；**已完成但暂不合入主干的 `share` 分支**（如外环黑盒测试、下阶段预起草、或同波回滚保留的健康分片）须先将提交持久化为隔离 ref（如 `git fetch <share_dir> <sha>:refs/kratos/staged/<phase>-<slug>` 或确认其分支留存于共享 `.git`）后再 `kill`，防跨阶段丢稿或豢养僵尸 worker。

## 2. 两层测试放飞、Wave 批处理红绿与后置精修
- **外环（可选，Track 级黑盒放飞）**：`spec.md` / `journeys.md` / 公开协议冻结后，可在 Track 启动期放飞起草**与内部签名零耦合**的外边界黑盒测试与 Golden Fixtures。**严禁提前合入主干活跃目录或打 `skip/ignore`**（防前序 Phase 触发 `GUARD_HIT` 或激活时逃出 `locked_tests.py`）；写手完成后按 §1 持久化到隔离 ref 再 `kill`，待目标 Phase `RED_WAVE` 作为**纯新增文件**随 `<red_sha>` 一并合入锁死。
- **内环（默认，Phase 级批红绿波）**：
  1. **Phase 薄骨架**：静态类型新模块先单次提交本 Phase 公开接口骨架（仅类型/Trait/路由签名 + `todo!()` 桩，顺手预留共享模块注册槽位）。
  2. **并行红测波（`LLM-IO`）**：并行派发正交 `red-tester`（`share`）纯写本 Phase 测试；仅可跑无锁极速静态检查，**严禁跑重构建/全量 verify**，写完在各自 `share` 分支提交并回传 `分支/SHA + 文件清单`。
  3. **单轨验红锁死（`CPU-Build` 1 槽）**：派 `integrator.md`（`inherit`）跑 `RED_WAVE`，单次编译确认每条新测均为断言/`todo!()` 真红灯，压成单次纯测试/夹具**非 merge commit `<red_sha>`**（健康正交分片可 `PARTIAL_PASS` 先锁死解锁下游 `coder`，仅打回故障 `red-tester` 后补第二枚 `<red_sha>`）；Coordinator 核对红灯摘要后落盘 `[red_lock: <7-char-sha>]` 并独立提交 `plan.md`。
  4. **并行实现波 + 单轨验绿列车**：并行派发正交 `coder`（`share`）；写手仅可跑无锁极速静态快检并在交工前做单分片静态清理，**严禁跑全量 `verify`/重链接/打包/coverage/E2E**（共享全局构建锁的重栈直接依托骨架在 `share` 分支提交纯净 diff）。`integrator` 以 `GREEN_WAVE` 批合并并跑单次门禁（`PARTIAL_PASS` 可对健康分片跑模块子集门禁先提交，全波收齐必补全量门禁；被打回写手若依赖已合入分片，先 rebase/sync 至最新 `HEAD` 或基于新 `HEAD` 重派）；Coordinator 收 ≤15 行摘要独立提交 `plan.md`。
  5. **Phase 绿灯减法精修（`Shape & Fine`）**：全波 `GREEN_WAVE` 全绿后、进 `e2a-verifier` 前，若存在跨分片旧路径退役（Zero Bonsai）或明显冗余，由单写手（或 Coordinator）对照 `product.md` 做 1 次减法提交 + 1 次 `integrator` 复验绿灯。

## 3. 保守异构流水线重叠与静动拆分（CPU-LLM Pipelining）
- 当本地占 `CPU-Build` / `GPU-Env` 槽跑 Phase $N$ 动态验证、`e2a-verifier` 或 `playtester` 时，Coordinator **可并发派发零构建争抢的 `LLM-IO` 任务**：
  - 针对冻结 `<sha>` 的**纯静态只读代码审校**（如 6 轴中的逻辑/边界/安全/品味/Zero Bonsai）：**不重复跑 `verify_scope.py`**（由动态 `e2a-verifier` 在运行 `L0`–`L4` 构建/测试**之前**的洁净树上单次执行，防生成未忽略产物炸出 `DIRTY_WORKTREE`），报告**仅纯文本回传或写 `.work/` / 会话产物目录**；
  - Phase $N+1$ 的只读 `recon`、纯文档，或基于冻结契约的外边界黑盒测试起草（落 `share` 并按 §1 持久化）。
- **三条硬红线**：
  1. **禁抢跑生产码**：Phase $N$ 未通过独立冷 `e2a-verifier` 前，严禁抢跑 Phase $N+1$ 生产代码。
  2. **Join 屏障**：所有并行静/动审查员全部退出前，严禁推进 `inherit` `HEAD` 或写入任何代码/账本文件（防撕裂读与脏树）。
  3. **Fail-Closed 聚合**：静动拆分审查汇总严格 Fail-Closed——任一子裁判判 `Blocked` 即 `Blocked`、任一判 `Fail` 即 `Fail`；热会话 Coordinator **只可机械并集汇总，严禁降级或豁免任何子裁判的 `Fail`**（争议另派冷裁判或交 HITL #4）。

## 4. Coordinator 减负与防踩坑
- **轻量协调**：Coordinator 只管 DAG、协调、监控、文件所有权、账本与人类沟通，不吞原始构建日志；`integrator` 无状态随时可替换。
- **裁运分离不可打破**：`integrator` 属交付环，**绝不可替代 Phase 末与终局的独立冷 `e2a-verifier`**；合流连打回 2 轮未收敛按 `PROTOCOL.md §3` 唤 `toolsmith` 或触 HITL #3。
- **派工透传必带项**：给 `share` 写手的 brief 须显式写明「① 先读 `AGENTS.md` 与 `kratos/PROTOCOL.md §4`（单轨模式口径）；② 独占文件所有权（及允许拼合的白名单注册表）；③ **薄验证禁令**（禁跑全量 verify/重构建/E2E，交工前在 `share` 分支完成单分片静态清理、提交并回传 `分支/SHA + 改动清单`）」。
