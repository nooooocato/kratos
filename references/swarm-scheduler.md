# Swarm Heterogeneous Scheduler（异构并发与单轨合流调度规范）

<!-- Provisional: >=3正交分片准入、每波2-4片上限、每波新起integrator与退役monitor待3-5条真实轨agy-telemetry compare验真 -->
> 仅当本 Phase 含 `>=3` 个文件正交分片并启用 `/swarm` 时按需加载；`<3` 分片或强耦合走串行委派，禁为凑并发硬拆。
> **核心物理法则**：云端 LLM 写/审近乎零争抢（宽并发），本地构建/全量测试/E2E 强吃 CPU·RAM·GPU·端口（单轨批处理）；Coordinator 严守轻量调度器，禁吞大片业务码或原始日志。

## 1. 三类资源槽与工作区隔离
| 资源槽 | 典型角色与任务 | 并发度 | 工作区与硬边界 |
| :--- | :--- | :--- | :--- |
| **`LLM-IO`** | `coder`、`red-tester`、`skeleton`、文档/配置、只读 `recon`、纯静态审 | **每波建议 2–4 片**（`>=5` 按模块/DAG 拆子波或先流式 `preflight` 再压合，防整波 `BOUNCE` 放大） | 写手用 `workspace: "share"`，**一文件一写手**（禁竞改共享注册表与治理文件）；纯静态只读审用 `workspace: "inherit"`，禁构建或写未忽略路径 |
| **`CPU-Build`** | `integrator`、动态 `e2a-verifier`、`toolsmith`、`L0`–`L4` 门禁 | **硬 1 槽互斥** | 独占 `workspace: "inherit"` 与共享增量缓存；禁 `>=2` 任务并发重构建或写 `inherit`（`toolsmith` 落 `scripts/` 先由 Coordinator 提交再放行） |
| **`GPU-Env`** | `playtester`、`toolsmith`（涉端口/渲染）、CDP/Playwright、真机 E2E | **硬 1 槽互斥** | 独占显存/端口/隔离数据目录；与 `CPU-Build` 共享产物或端口时串行；退场清完后台进程 |

- **主工作区洁净交接**：唤醒 `integrator`/`e2a-verifier` 前保 `inherit` 洁净；`integrator` 或 2-Bounce 单槽写手运行期间禁并发只读扫描 `inherit`。
- **退场与持久化**：仅合入或确认废弃后才 `kill` `share` 写手；**`integrator` 每波新起、波毕即 `kill`**（轻档空闲 2–3 分钟缓存过半驱逐，不跨波复用）；暂不合入但需保留的健康 `share` 提交先确认存于共享 `.git` 或持久化为 `refs/kratos/staged/<phase>-<slug>` 再 `kill`。

## 2. 两层测试放飞与按风险混合红绿波
- **外环（可选，Track 级黑盒放飞）**：`spec.md`/`journeys.md`/公开协议冻结后，可提前起草零内部耦合的黑盒测试与 Golden Fixtures；**禁提前合入活跃目录或打 `skip/ignore`**，持久化到隔离 ref 后 `kill`，待目标 Phase `RED_WAVE` 随 `<red_sha>` 一并锁入。
- **内环（Phase 级单波混合红绿，禁按子 Milestone 碎拆同步波）**：
  1. **按需极薄骨架（`SKELETON_WAVE`）**：仅当跨 `>=2` 写手共享新公开契约、`red-tester` 依赖新签名或存在共享注册槽（如 `lib.rs`/`mod.rs`/路由表）时启用。**DAG 铁律**：上游改公开类型/依赖且有下游消费方时，在此一次编译锁死签名或拆前后小波，禁上下游同波盲写。仅含签名/fail-loud 桩与注册槽；需深读旧码时派短命 `skeleton`（`share`）交 `integrator` 落 `<skeleton_sha>`（确须改旧 `[red_lock]` 时先凭 `[TEST_DISPUTE]` + `git notes` 单提）。
  2. **按风险分流并发起飞（`LLM-IO` 混合波）**：
     - **高危分片**（核心契约、安全/权限/沙箱、状态机/持久化、公共 API/CLI、高危核心交互）：派 `red-tester`（`share`）纯写红灯测试；
     - **低风险正交分片**（纯展示 UI/样式、文案、常量/日志调优或已有覆盖的内部重构，且文件完全正交）：跳过独立 `red-tester`（**禁擅降高危分片**），并行派 `coder` 一步交工留待 `GREEN_WAVE` 一并合入（禁碰高危测试目录与锁测）。
     - **薄验证与流式 `preflight`**：写手交卷前必跑零构建/无锁单文件格式化与语法快检（强编译型仓的无锁快检按本仓 `AGENTS.md`/`guides/` 执行；禁跑重构建/全量 verify），提交后回传**不可变 SHA + 改动清单**。门禁 `lint_cmds`/`test_cmds` 须 **check-only**（格式化在分片提交前完成）。慢席编码时，可先由 `integrator` 调 `kratos_ctl.py preflight` 在热缓存上流式预检（不提交、自动回滚）早抓编错。
  3. **单轨验红锁死（`RED_WAVE`，仅高危分片）**：`integrator.md` 调 `kratos_ctl.py merge-wave --wave red`（两步令牌确认真红灯后原子提交 `<red_sha>`）；Coordinator 核摘要后独立写入 `[red_lock: <7-char-sha>]` 并提交 `plan.md`（未落锁前禁写非十六进制占位）。全低风险 Phase 跳过。
  4. **高危实现波 + 单轨验绿（`GREEN_WAVE`）**：基于含 `[red_lock]` 的 `HEAD` 派高危 `coder`（锁测只读），连同低风险 SHA 交 `integrator` 跑 `kratos_ctl.py merge-wave --wave green --collect-all-lint --locks-from-plan <plan.md>`（多包仓加 `--keep-going`/`--no-fail-fast`）。门禁全绿即压合单次提交，任一失败自动整波回滚 `BOUNCE`/`CONFLICT`（保留健康分片 SHA）。**2-Bounce 收敛（仅限 `GREEN_WAVE`）**：连吃 2 轮 `BOUNCE` 即停乒乓——跨分片胶水则 `kill` `integrator` 后切回 `inherit` 单槽由 1 席写手依次 `merge --squash` 一次拉绿（仍守锁测只读与禁碰治理，提交后 Coordinator 立刻跑 `verify_scope.py --base <PRE_WAVE> --locks-from-plan <plan.md>` 并核 `git diff --raw --no-renames <PRE_WAVE>..HEAD` 无治理及 `120000/160000`）；缺工具或规格冲突唤 `toolsmith` 或触 HITL #3。Coordinator 收 ≤15 行摘要后独立提交 `plan.md`。

## 3. 静动并行冷验（CPU-LLM Pipelining）
- **重 Phase / 终局 6 轴审推荐**：冻结 `<green_sha>` 后同轮并派静态冷审席（`LLM-IO`，只读 `inherit`，1–2 席，禁构建/写盘）+ 动态验真席（`CPU-Build`，洁净树首跑 `verify_scope.py` + `L0`–`L3`，锁测修改/断言下降叠加 `spec.md` 变更必判 `[CONTRACT_MUTATION]`）；**`playtester` 须独立 `invoke_subagent` 零源码启动**（`GPU-Env`，禁入编码/审校看板）。同窗可重叠 Phase $N+1$ 只读 `recon` 或外边界黑盒测试起草。
- **三条硬红线**：① Phase $N$ 未过冷 `e2a-verifier` 前**禁抢跑** Phase $N+1$ 生产码；② **Join 屏障**：全员退出前禁推进 `inherit` `HEAD` 或写码/账本；③ **Fail-Closed 聚合**：任一 `Blocked` 即 `Blocked`、任一 `Fail` 即 `Fail`，Coordinator 禁降级豁免。

## 4. Coordinator 减负、止损与派工透传
- **换窗与单席止损**：多栈大需求优先按栈拆小轨；**严守「1 重轨 = 1 新鲜 Root 会话」**，归档完或里程表过 `350K` 禁同窗开新轨（含 `/goal`）。单 worker 同错连卡 2 轮或反复改同一文件未收敛时，立刻停改报 `BLOCKED` 换路或交主线；**长耗时后台命令（`>120s`）必设 `NotificationTimeoutSeconds`**（替代已退役的 LLM `monitor` 轮询，零误报、零额外费用；`/goal` 无人值守 `/swarm` 可选由 Coordinator 挂 `600–900s` + `TimerCondition="any"` 一次性兜底 `schedule` 计时器，禁挂周期 cron）。`integrator` 绝不可替代冷 `e2a-verifier`。
- **派工透传必带项**：
  - **全体业务 worker**：① 展开 `<plugin_dir>` 为绝对路径；② 发帖一律 `@coordinator` 开头、互称用反引号、禁 `@` 他席或 `@all`；③ 交工结束本轮待命（`since` 传消费唤醒批最大 `seq`，禁传自身发帖 `seq`；`kratos_hook` 自动兜底 `mentions_only=true`、星型拓扑与本机 `agy-fast --cli` 提示）。
  - **追加给 `share` 写手**：① 先读仓根 `AGENTS.md`（免冷读整份 `PROTOCOL.md`）；② 独占文件白名单与锁测只读（禁碰共享注册表与治理）；③ 交卷前跑无锁单文件快检（禁重构建/全量 verify），提交后回传不可变 SHA + 改动清单。
- **游标防漏读**：`last_seen_seq` 仅随实际消费消息递增，**禁被自身 `add`/`post_message` 返回 `seq` 覆写**；回复用户前清在途 `read_board`。
