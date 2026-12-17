---
name: kratos-work
description: >-
  按活跃 Track 的 spec.md 与 plan.md 自治推进开发、触发盘中工具匠、做绿灯减法精修与 Phase E2A 验真时使用；
  不用于初始化仓库或新建 Track。
---

# Kratos Work（自治闭环 + 摩擦工具匠 + 品味精修）

在清晰的护栏内彻底释放执行自治力；只在真撞墙、绕圈或终局验收时打断人类。

## 1. 渐进开工（兼容轻量模型 Rush）
- 读 `kratos/PROTOCOL.md`、`tracks.md`、活跃轨的 `spec.md` / `plan.md`（优先按 `spec.md` 的**起始锚点**与上一 Phase 的 3 行交接快照定点装填，免全仓盲扫）、`tech-stack.md`（扫一眼模块硬边界禁区）、命中的 `decisions/ACTIVE.md` 条款与 `knowledge/index.md` 相关知识卡；**若本阶段触及特定语言/专有工具链，按需加载 `kratos/guides/` 或 `.agents/skills/` 对应 SOP**。
- **跨会话 2 行回显**：若系新会话续推，开工首句用 2 行人话回显「当前 Phase + 已签的核心必保与放弃底线」，**回显后直接继续开工、勿停等人类回复**，防人类失忆。
- **起跑线而非只读牢笼**：起始锚点仅省去盲搜并锁死显式禁改区；遇编译/测试报错追根因时，允许按需点开表外调用链，严禁因白名单盲猜 API。
- 若 `kratos/tracks.md` 中该轨道仍为 `[ ]`，顺手将其置为 `[~]`（随首个 Milestone 一并提交，不必单发空提交）；严禁偷读 `archive/` 或提前实现 `product-ambitions.md`。

## 2. 里程碑自治内循环（支持原生并行 / Swarm 与 `git worktree`）
- **何时并行、何时串行**：
  - 同一 Phase 内**文件/模块边界完全正交**的 Milestone，可用 `/swarm`（写手 `workspace: "share"`，读/验 `inherit`）或并行 subagent 推进；存在共享状态或隐性耦合的坚决串行。
  - 死守**“一文件一写手”**：并行分片只改各自代码/测试，**禁止多写手同时改 `plan.md`**，合入验绿后由主 Worker 统一勾 `[x]` 提交。
  - 无 `/swarm` 时可用仓外 `git worktree` 隔离，**无论成功或失败中断必 `git worktree remove --force` 并删临时分支**，严禁直接删目录留死锁元数据。

逐个或按正交分片推进 `plan.md` 中待完成的 Milestone（标记 `[~]`）：
1. **量化护栏 + 断言锁**：
   - 逻辑、协议与状态机先写失败测试（`L0`/`L1`）再实现；测外部行为契约，少给胶水代码打脆 Mock。
   - **硬死线（断言锁）**：测试用例**跑出预期红灯并落盘后即自动锁定**（无需中途停下等人类批准），实现阶段**严禁未经人类允许擅自删改或弱化断言来凑绿灯**（若获人类特批修改既有已提交断言，须在 `plan.md` 留一句备注防冷裁判误报）。
   - 遇到纯数值/性能调优，调用 `kratos-hillclimb` 纪律（冻结裁判 + 噪底 + 单变量即刻回滚）。
2. **摩擦中断 → `[Sub: Toolsmith]`（治盲改与直奔终点癖）**：
   - **触发条件**：内部状态靠猜、日志不足定位、数据构造繁琐、或**同一故障/状态机连修 2 轮仍未收敛**。
   - **历史回归二分**：若属跨多提交才冒出的回归，先暂存脏工作树或用干净临时 worktree，配合 `.work/tools/` 忽略复现脚本做 `git bisect` 二分定位；**定位结束无论成败必执行 `git bisect reset`**，防滞留 detached `HEAD`。
   - 动作：**立刻停止在主线堆布尔开关与补丁**，按 `<plugin_dir>/references/specialists/toolsmith.md`（找不到插件路径或无可执行子代理时，直接在仓库根 `.work/tools/` 隔离造探针并自测，严禁改业务代码）造最小诊断探针/复现脚本/Fuzz 裁判；拿回「脚本路径 + 命令 + 观测事实」后继续。若实测证明 `spec.md` 前提不成立或撞上 `PROTOCOL.md §3` 救火阈值，**立刻停机，带着失败输出与实测证据升级找人类拍板**。
3. **绿灯后减法精修（Shape & Fine）**：
   - 测试全绿只管对错，不管好坏。提交前对照 `product.md` 品味基线做一轮减法：削掉为过边界硬堆的防御性 `if-else`、拉平深层嵌套、理顺命名、确认无 `0`-caller 盆景与残余旧路径，复跑 `spec.md` 指定门禁（默认 `L0`–`L2`）全绿。
4. **单次原子提交**：串行推进时将代码改动与 `plan.md`（标 `[x]`）合并为 **1 次** Conventional Commit（在 commit 正文或 `git notes` 附简洁验证摘要，不发单独的 `plan` 水提交）。

## 3. Phase 完结：中间 Phase `E2A` 与终局直交 Review
当某 Phase 最后一个 Milestone 完成时：
1. **若为中间 Phase**：
   - 派独立干净上下文子代理按 `<plugin_dir>/references/specialists/e2a-verifier.md` 执行验真（仅给 `spec.md`、`plan.md`、本阶段精确 `git diff <prev_checkpoint_or_base>..HEAD`、验证命令及命中的知识卡；严守 5 条 E2A 不变量：**能力匹配、零静默降级与新鲜证据、校验与性能物理隔离、后台进程用完必清、反断言作弊核查**；修缺陷最多 2 轮，仍不过立刻带证据上报人类）。
   - 若 E2A 后发现需要大改或超过 4–5 个计划外修复，禁止在未设 checkpoint 的 Phase 里无尽追加提交——追加明确子 Phase 或封轨另起。
   - **写入 3 行交接快照 + Checkpoint**：
     - 取**最后一次已验代码 commit** 的 7 位 SHA（`$sha`）与验真摘要（附入 `git notes` 或提交正文）；
     - 在 `plan.md` 该 Phase 末尾补 3 行干净事实（**核心改动文件 / 接口或状态变化 / 留给下阶段的暗坑**）并在标题追加 `[checkpoint: <$sha>]`；
     - 单独提交 `plan.md`（`docs(kratos): checkpoint phase <N>`——**唯一允许单独提交 `plan.md` 的例外，严禁 `--amend` 已验代码 commit**）；
     - **默认不打断人类直接推进下一 Phase**，仅当上下文已明显偏重时暂停提示人类清屏开新窗。
2. **若为 Final Phase**：
   - **直接切入 `kratos-review`**，由其派发冷上下文 `e2a-verifier` 验真并合成终局 **6 轴**实证报告，最后交由人类做**唯一一次终局验收签字**，通过后完成四步归档提纯。
