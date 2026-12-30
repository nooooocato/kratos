# Swarm Heterogeneous Scheduler（异构并发与单轨合流调度规范）

<!-- Provisional: >=3正交分片准入、每波2-4片上限与每波新起integrator待3-5条真实轨agy-telemetry compare验真 -->
> 仅当本 Phase 含 `>=3` 个文件正交分片并启用 `/swarm` 时加载；`<3` 分片或强耦合走串行委派，禁硬拆。
> **物理法则**：云端 LLM 写/审宽并发，本地构建/全量测/E2E 单轨互斥；Coordinator 严守轻量调度，禁吞大片业务码或原始日志。

## 1. 三类资源槽与工作区隔离
| 资源槽 | 典型角色 | 并发度 | 工作区与硬边界 |
| :--- | :--- | :--- | :--- |
| **`LLM-IO`** | `coder`/`red-tester`/`skeleton`/文档/只读 `recon`/静态审 | 每波 2–4 片（`>=5` 按 DAG 拆子波防 `BOUNCE`） | 写手用 `share`、**一文件一写手**（禁碰注册表/治理）；静态审用 `inherit`、禁构建写盘 |
| **`CPU-Build`** | `integrator`/动态 `e2a-verifier`/`toolsmith`/`L0`–`L4` | **硬 1 槽互斥** | 独占 `inherit` 与增量缓存；禁并发重构建（`toolsmith` 落 `scripts/` 先提交再放行） |
| **`GPU-Env`** | `playtester`/`toolsmith`（端口/渲染）/CDP/真机 E2E | **硬 1 槽互斥** | 独占显存/端口/隔离目录；与 `CPU-Build` 共享产物/端口时串行；退场清后台进程 |

- **洁净交接与退场**：唤 `integrator`/`e2a-verifier` 前保 `inherit` 洁净；运行期禁并发扫 `inherit`。
<!-- Provisional: /swarm插件hook不派发故强制波毕全kill待>=5条真实轨验真，连续5轨零触发即删 -->
  插件 Hook 不在 `/swarm` worker 内触发，须在合入或持久化为 `refs/kratos/staged/<phase>-<slug>` 后**波毕全员 `kill`**（含 `coder`/`red-tester`/`integrator`，禁跨波滞留膨胀）；合入/持久化前禁 `kill`。

## 2. 两层测试放飞与按风险混合红绿波
- **外环（可选，Track 级黑盒放飞）**：公开协议冻结后可提前起草零耦合黑盒测试与 Golden Fixtures；**禁提前合入活跃目录或打 `skip/ignore`**，持久化隔离 ref 后 `kill`，待 `RED_WAVE` 一并锁入。
- **内环（Phase 级单波混合红绿，禁按 Milestone 碎拆同步波）**：
  1. **极薄骨架（`SKELETON_WAVE`，按需）**：仅跨 `>=2` 写手共享新契约、`red-tester` 依赖新签名或有共享注册槽时启用（上游改公开类型须在此锁死或拆波，禁上下游盲写）。
     仅含签名/fail-loud 桩与注册槽；深读旧码派短命 `skeleton`（`share`）交 `integrator.md` 落 `<skeleton_sha>`（改旧 `[red_lock]` 先走 `[TEST_DISPUTE]` + `git notes`）。
  2. **混合波起飞（`LLM-IO`）**：高危分片（契约/安全/状态机/公开 API/高危交互）派 `red-tester`（`share`）写纯红测；
     低风险正交分片（纯展示 UI/文案/常量/已有覆盖内部重构，**禁擅降高危**）并行派 `coder` 一步交工留待 `GREEN_WAVE` 合入（禁碰锁测）。
     写手交卷前跑无锁单文件快检（禁重构建/全量 verify），回传不可变 SHA + 清单；慢席编码时可由 `integrator` 调 `kratos_ctl.py preflight` 借热缓存预检（不提交）。
  3. **验红锁死（`RED_WAVE`，仅高危）**：`integrator` 调 `kratos_ctl.py merge-wave --wave red`（两步令牌确认真红灯落 `<red_sha>`）；
     Coordinator 核摘要后独立写入 `[red_lock: <7-char-sha>]` 提交 `plan.md`（未落锁禁写占位）。全低风险跳过。
  4. **实现与单轨验绿（`GREEN_WAVE`）**：基于含 `[red_lock]` 的 `HEAD` 派高危 `coder`（锁测只读），连同低风险 SHA 交 `integrator` 跑 `kratos_ctl.py merge-wave --wave green`（详见 `integrator.md`）。
     全绿压合单提交，失败回滚 `BOUNCE`/`CONFLICT`（保留健康 SHA）。
     - **2-Bounce 收敛（仅 `GREEN_WAVE`）**：连吃 2 轮 `BOUNCE` 即停乒乓——跨分片胶水则 `kill` `integrator` 后切回 `inherit` 单槽由 1 写手 `merge --squash` 一次拉绿
       （守锁测只读与禁碰治理，提交后 Coordinator 跑 `verify_scope.py --base <PRE_WAVE> --locks-from-plan <plan.md>` 并核 `git diff --raw --no-renames <PRE_WAVE>..HEAD` 无治理及 `120000/160000`）；
       缺工具或规格冲突唤 `toolsmith` 或触 HITL #3。Coordinator 收 ≤15 行摘要独立提交 `plan.md`。

## 3. 静动并行冷验（CPU-LLM Pipelining）
- **重 Phase / 终局 6 轴审**：冻结 `<green_sha>` 后同轮并派静态冷审（`LLM-IO`，只读 `inherit`，禁构建写盘）+ 动态验真（`CPU-Build`，洁净树首跑 `verify_scope.py` + `L0`–`L3`，锁测/断言下降叠 `spec.md` 变更必判 `[CONTRACT_MUTATION]`）；
  **`playtester` 独立 `invoke_subagent` 零源码启动**（`GPU-Env`，禁入看板）。同窗可重叠下阶段只读 `recon` 或外边界黑盒测试起草。
- **三条硬红线**：① 未过冷 `e2a-verifier` 前**禁抢跑**下阶段生产码；② **Join 屏障**：全员退场前禁推 `inherit` `HEAD` 或写码/账本；③ **Fail-Closed**：任一 `Blocked`/`Fail` 即生效，禁降级豁免。

## 4. Coordinator 止损与派工透传
- **换窗与止损**：多栈大需求优先按栈拆小轨；薄主控（Root `<160K`）支持单窗连推大轨或已签字的过夜多轨 `/goal`（每轨停 `[R]` 于独立分支并写 `.work/morning-digest.md`），
  但 Root 一旦归档完且偏重、或里程表过 `350K`/`420K`，**仍严禁同窗开新波/新轨（含 `/goal`，须停排后继并刷部分 `.work/morning-digest.md`）**。
  单 worker 同错连卡 2 轮即停报 `BLOCKED`；**长命令（`>120s`）必设 `NotificationTimeoutSeconds`**（`/goal` 无人值守 `/swarm` 可挂 `600–900s` + `TimerCondition="any"` 一次性 `schedule`，禁周期 cron）。`integrator` 不替代冷 `e2a-verifier`。
- **派工透传**（`mentions_only=true`、星型拓扑、2-Fix 止损与本机 `agy-fast --cli` 由 `kratos_hook` 自动兜底）：
  - 全体 worker：展开 `<plugin_dir>` 绝对路径；明确交工边界与待命游标（`since` 传消费批最大 `seq`，禁传自身发帖 `seq`）。
  - `share` 写手追加：先读仓根 `AGENTS.md`；独占文件白名单与锁测只读（禁碰注册表与治理）；交卷跑无锁快检，回传不可变 SHA + 清单。
- **游标防漏读**：`last_seen_seq` 仅随消费递增，**禁被自身 `add`/`post_message` 返回 `seq` 覆写**；回复用户前清在途 `read_board`。
