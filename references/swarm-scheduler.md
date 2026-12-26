# Swarm Heterogeneous Scheduler（异构并发与单轨合流调度规范）

> 仅在启用 `/swarm` 时由 Coordinator 按需加载；单会话或 1–2 个强耦合小 Milestone 直接串行，禁为凑并发硬拆。
> **核心物理法则**：云端 LLM 写/审近乎零本地争抢（宽并发），本地编译/链接/全量测试/E2E 强吃 CPU·RAM·GPU·端口（单轨批处理）；Coordinator 严守轻量调度器定位，禁吞大段业务源码或原始构建日志。

## 1. 三类资源槽与工作区隔离
| 资源槽 | 典型角色与任务 | 并发度 | 工作区与硬边界 |
| :--- | :--- | :--- | :--- |
| **`LLM-IO`** | `coder`、`red-tester`、`skeleton`、文档/配置、只读 `recon`、纯静态审计 | **宽并发**（按正交性、API 限速与合流吞吐自定） | 写手必用 `workspace: "share"`，**严格一文件一写手**（禁同波竞改共享注册表），禁碰治理文件（`kratos/` 账本与仓根 `AGENTS.md`）；纯静态只读审用 `workspace: "inherit"`，禁触发构建或写未忽略路径 |
| **`CPU-Build`** | `integrator`、动态 `e2a-verifier`、`toolsmith`（本机自测）、`L0`–`L4` 门禁 | **硬 1 槽互斥** | 独占 `workspace: "inherit"` 与共享增量缓存；严禁 `>=2` 个任务并发重构建或写 `inherit`（`toolsmith` 落 `scripts/` 跟踪文件须先由 Coordinator 提交再放行） |
| **`GPU-Env`** | `playtester`、`toolsmith`（涉端口/渲染）、CDP/Playwright、真机 E2E | **硬 1 槽互斥** | 独占显存/端口/隔离数据目录；与 `CPU-Build` 共享产物或端口时串行，物理隔离才可错开；退场清完后台进程 |

- **主工作区洁净交接与读隔离**：唤醒 `integrator` 或 `e2a-verifier` 前，Coordinator 须保 `inherit` 无未提交改动；`integrator`（`merge-wave`/`preflight`）或 2-Bounce `inherit` 单槽写手执行期间禁并发只读扫描 `inherit`。
- **安全退场、复用与持久化**：
  - 仅在合入或确认废弃后才 `swarm kill` 清理 `share` 写手。
  - `integrator` 同 Phase 短间隔（`<4m`）可 `waiting` 复用；空闲预计 `>4m`、上下文偏重或跨 Phase 时先 `kill` 再以新后缀名另起（连遇 2 轮 `BOUNCE` 停止重开，按 §2 步骤 4 收敛）。
  - 暂不合入但需保留的健康 `share` 提交（外环黑盒测试、回滚保留的健康分片）须先确认留存于共享 `.git` 或持久化为隔离 ref（`git fetch <share_dir> <sha>:refs/kratos/staged/<phase>-<slug>`）后再 `kill`。

## 2. 两层测试放飞、按风险混合红绿波与后置精修
- **外环（可选，Track 级黑盒放飞）**：`spec.md` / `journeys.md` / 公开协议冻结后，可提前起草与内部签名零耦合的外边界黑盒测试与 Golden Fixtures。**严禁提前合入主干活跃目录或打 `skip/ignore`**；写手完成后持久化到隔离 ref 再 `kill`，待目标 Phase `RED_WAVE` 作为纯新增文件随 `<red_sha>` 一并锁入。
- **内环（默认，Phase 级按风险混合红绿波）**：
  1. **按需极薄骨架（`SKELETON_WAVE`）**：
     - 适用条件：跨 `>=2` 写手共享的新公开契约、独立 `red-tester` 依赖的新签名，或**任何影响编译可达性/路由接线的共享注册槽**（如 `lib.rs`/`mod.rs`/路由表，必须在此预埋槽位，禁留到并发波竞改）。**DAG 依赖铁律**：凡上游库改公开类型/字段/错误变体或依赖声明且存在下游消费方，须在此一次性编译锁死全量签名，或合为单写手/拆前后小波，**禁上下游未锁全签名同波盲写**。
     - 仅含签名、`todo!()`/`NotImplementedError` 桩、预埋注册槽与编译断裂点机械 fail-loud 占位（优先增量兼容，确须改旧 `[red_lock]` 才可编译时由 Coordinator 先凭 `[TEST_DISPUTE]` + `git notes` 单提）。
     - Coordinator 禁通读大批业务码亲写骨架；需深读既有代码时派 1 路短命 `skeleton` 写手（`share`）交 `integrator` 跑 `SKELETON_WAVE` 压合提交 `<skeleton_sha>`。
  2. **按风险分流并发起飞（`LLM-IO` 混合波）**：
     - **高危分片**（核心契约、安全/权限/沙箱、状态机/持久化、公共 API/CLI、高风险核心交互）：派 `red-tester`（`share`）纯写红灯测试；
     - **低风险正交分片**（纯展示 UI/样式、文案、常量/日志调优或既有测试覆盖的内部重构，且文件与高危分片完全正交、单测与未实现桩隔离）：跳过独立 `red-tester`（无需全员硬卡 `RED_WAVE`，**禁擅自把高危分片降级跳过红锁**），与本波 `red-tester` 并行派 `coder` 一步交工，留待 `GREEN_WAVE` 一并合入（禁碰高危测试目录与锁测）。
     - **分级薄验证与流式 `preflight`**：写手交卷前**必跑零构建/无锁单文件格式化与语法快检**（如 `rustfmt --check <files>`、`oxlint`、`ruff`；禁跑重构建/全量 verify，除非本仓 `AGENTS.md` 授权共享缓存单包轻检），提交后回传**不可变 commit SHA + 改动清单**。慢席仍在编码时，对已交卷分片可立即由 `integrator` 调 `kratos_ctl.py preflight` 在主仓 `inherit` 原地分离头热缓存上流式预检（绝不提交、自动回滚），早抓编错/lint 并行回炉，消灭 `CPU-Build` 空转。
  3. **单轨验红锁死（`RED_WAVE`，仅高危分片）**：
     - 派/唤醒 `integrator.md` 调 `kratos_ctl.py merge-wave --wave red`（两步隔离令牌确认：先静态洁净 + 真红灯审尾日志，再凭 `CONFIRM_TOKEN` 原子提交单次非 merge `<red_sha>`）。
     - 任一分片不合格则整波 `BOUNCE` 打回责任 `red-tester`（保留健康分片 commit SHA 待重跑）；未落锁前 `plan.md` 勿写非十六进制占位锚点，Coordinator 收摘要后才将 `[red_lock: <7-char-sha>]` 写入并独立提交 `plan.md`。全低风险 Phase 跳过本步。
  4. **高危实现波 + 全 Phase 单轨验绿（`GREEN_WAVE`）**：
     - 基于含 `[red_lock]` 的 `HEAD` 派发高危 `coder`（`share`，对锁测只读）；连同步骤 2 的低风险 `coder` commit SHA 一并交 `integrator` 调 `kratos_ctl.py merge-wave --wave green --collect-all-lint --locks-from-plan <plan.md>`（多包仓门禁优先加原生 `--keep-going`/`--no-fail-fast`，一次抓齐全部故障分片并行打回）。
     - 门禁全绿即压合单次提交；任意失败或冲突一律整波自动回滚 `BOUNCE`/`CONFLICT`（保留健康分片 SHA，仅打回缺陷写手重跑；若 `PRE_WAVE_CHECK: FAIL` 实证基线损坏先修基线）。**2-Bounce 强制收敛（仅限 `GREEN_WAVE`，`RED_WAVE` 禁走）**：同波连吃 2 轮 `BOUNCE` 即停乒乓——属跨分片胶水则先 `kill` `integrator` 保 `CPU-Build` 互斥，切回 `inherit` 单槽由 1 席写手依次 `merge --squash` 吞入各分片 SHA 借热缓存一次拉绿提交（仍守锁测只读与禁碰治理文件，提交后 Coordinator **立刻跑 `verify_scope.py --base <PRE_WAVE> --locks-from-plan <plan.md>` 并核 `git diff --raw --no-renames <PRE_WAVE>..HEAD`** 确无治理文件及 `120000/160000` 条目再落 `plan.md`）；属缺工具或规格冲突唤 `toolsmith` 或触 HITL #3。Coordinator 收 ≤15 行摘要后独立提交 `plan.md`。
  5. **Phase 绿灯减法精修（`Shape & Fine`）**：全波绿灯后、进 `e2a-verifier` 前，若存在跨分片旧路径退役（Zero Bonsai）或明显冗余，派单写手（`share`）做 1 次减法提交 + `integrator` 复验。

## 3. 保守异构流水线重叠与静动拆分（CPU-LLM Pipelining）
- **静动并行冷验（默认推荐用于重 Phase / 终局 6 轴审）**：冻结 `<green_sha>` 后同轮并派：
  - **静态冷审席（`LLM-IO`，只读 `inherit`，1–2 席）**：仅读冻结 `git diff`/只读源码审契约/Zero Bonsai/并发安全/品味（按需加专项安全审），禁构建、禁 `git status` 或写盘；
  - **动态验真席（`CPU-Build`，1 席）**：洁净树首跑 `verify_scope.py`（锁测修改/断言下降红旗叠加 `spec.md` 变更必判 `[CONTRACT_MUTATION]`）+ `L0`–`L3`（复用主线预跑 `L4`，禁改跟踪文件）；**`playtester` 须独立 `invoke_subagent` 零源码启动**（`GPU-Env`，**禁入编码/审校 `/swarm` 看板**，`L0`–`L3` 绿后或隔离启动）；
  - 同窗可重叠 Phase $N+1$ 只读 `recon`、纯文档或冻结契约外边界黑盒测试起草（落 `share` 持久化）。
- **三条硬红线**：
  1. **禁抢跑生产码**：Phase $N$ 未过独立冷 `e2a-verifier` 前，禁写 Phase $N+1$ 生产代码。
  2. **Join 屏障**：所有并行静/动审查员退出前，禁推进 `inherit` `HEAD` 或写代码/账本。
  3. **Fail-Closed 聚合**：任一子裁判判 `Blocked` 即 `Blocked`、任一判 `Fail` 即 `Fail`；Coordinator 只做机械并集汇总，**禁降级或豁免子裁判 `Fail`**。

## 4. Coordinator 减负与防踩坑
- **轻量协调与换窗节奏**：只管 DAG、文件所有权、账本与人类沟通，不吞大片业务码或原始构建日志；强耦合 1–2 个编译型分片优先非 `/swarm` 串行免盲写打回；**严守「1 重轨 = 1 新鲜 Root 会话」**，归档完或里程表过 `350K` 禁止在同窗开新轨（即便过夜 `/goal` 亦须按轨切新窗，防 400K+ 缓存断崖）。
- **裁运分离**：`integrator` 绝不可替代独立冷 `e2a-verifier`；连遇 2 轮 `BOUNCE` 按 §2 步骤 4 收敛到单槽 `inherit`、唤 `toolsmith` 或触 HITL #3。
- **派工透传必带项**：
  - **全体业务 `/swarm` worker（`monitor`/`narrator` 除外）**：① 展开 `<plugin_dir>` 为绝对路径（worker 不继承 `rules/`）；② 看板发帖一律 `@coordinator` 开头，互称用反引号、禁 `@` 他席或 `@all`；③ 交工后直接结束本轮待命（`since` 仅传消费唤醒批最大 `seq`，禁传自身发帖 `seq`；`kratos_hook` 自动兜底 `mentions_only=true` 及本机存在 `agy-fast` 时的 `--cli` 批处理提示），仅响应 `@<本席>`。
  - **追加给 `share` 写手**：① 先读仓根 `AGENTS.md`（无需冷读整份 `PROTOCOL.md`）；② 本波独占文件白名单与锁测只读（禁碰共享注册表与治理文件；低风险早分叉 `coder` 禁碰高危测试目录且单测与未实现桩隔离）；③ **分级薄验证**：交卷前必跑零构建单文件格式化/语法快检（禁重构建/全量 verify），在 `share` 提交后回传**不可变 commit SHA + 改动清单**。
- **游标防漏读**：`last_seen_seq` 仅随实际消费消息单调递增，**严禁用自身 `add`/`post_message` 返回 `seq` 覆写**；回复用户前若有在跑 worker，先 `read_board` 清在途回执。
- **可选看门狗**：短平快波次与议会免挂 `monitor`；仅无人值守过夜 `/goal` 或跨多 Phase 长跑且宿主含 `swarm_monitor` 时按需启用，按 `agy-models.md` 配轻档（缺额默认不挂，除非用户同意继承默认）。
