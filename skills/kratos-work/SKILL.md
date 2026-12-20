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
- **并行纪律**：同 Phase 文件边界完全正交的 Milestone 可用 `/swarm`（写手 `workspace: "share"`，读/验 `inherit`）或仓外 `git worktree` 并行推进，存在耦合则坚决串行；**一文件一写手、禁止并行改 `plan.md`**，合入验绿后由主 Worker 统一勾 `[x]` 提交，退场无论成败清理隔离环境与临时分支。**干净上下文透传**：子代理/`/swarm` 写手默认看不到本 Skill，派发 brief 须显式令其先读仓内 `AGENTS.md` 与 `kratos/PROTOCOL.md §4`（TDD/断言锁/精修），并写清目标 spec 锚点、文件所有权、验收命令与提交归属（禁碰 `plan.md`，由主 Worker 合入提交）。

逐项推进待完成 Milestone（标 `[~]`）：
1. **TDD 与断言锁**：逻辑、协议与状态机先写失败测试再实现，按持久模块/领域边界组织测试（禁按临时 Milestone/Track 编号堆大杂烩），测外部行为少打 Mock；涉及 UI/CLI/API 或有状态交互时，验证驱动只装入工作区隔离 dev 依赖 / `.venv` / 非发布脚本（严禁混入生产依赖、全局安装或埋生产测试后门；前置驱动/裁判 Milestone 落地可跑后立刻回写 `PROTOCOL.md §5`，中途发现缺驱动须补前置 Milestone 或上报，禁静默降级），并同步提交覆盖本阶段全部新增/改动交互入口的真实 E2E 用例（用隔离假数据；持久化状态须先重载再经程序导出/查询/界面回读断言，无状态 CLI/只读 UI 核验真实输入→输出/渲染产物）；**测试跑出预期红灯落盘后即锁定，未经人类允许严禁删改弱化断言**（获批修改既有断言须在 `plan.md` 留备注防冷审误报）。纯数值/性能调优切入 `kratos-hillclimb`。
2. **摩擦中断 → Toolsmith**：内部状态靠猜、日志不足或**同一故障连修 2 轮未收敛**时，立刻停堆补丁，派 `toolsmith.md`（无可执行子代理则直接在 `.work/tools/` 自造自测，不改业务码）造最小诊断探针/复现脚本；跨提交回归可用 `git bisect` 二分，结束须恢复正常分支。若实测证伪 `spec.md` 前提或撞上 `PROTOCOL.md §3` 阈值，带证据升级找人类。
3. **Shape & Fine 减法精修**：绿灯后对照 `product.md` 削防御性废码、拉平嵌套、确认 Zero Bonsai，复跑门禁全绿。
4. **原子提交**：将代码与 `plan.md`（标 `[x]`）合并为单次提交，验证摘要附 commit 正文或 `git notes`。
- **轨外发现不扩 scope**：施工中顺手发现但超出本轨边界的近期缺陷或技术债，不顺手修改本轨范围，直接以 1 行记入 `kratos/BACKLOG.md`（取 `next_id` 并更新顶部计数）；若已满额 `30 / 30`，**禁止**在当前 Track 分支夹带无关 Tiny Bypass 代码提交，只可合并明显重复项或记入 Phase 报告请人类裁决腾位/扩容。

## 3. Phase 完结：冷验交接与终局转 Review
1. **中间 Phase**：
   - 派独立干净上下文按 `<plugin_dir>/references/specialists/e2a-verifier.md` 验真（遇 `Fail` 修缺陷最多 2 轮，仍不过或判 `Blocked` 均带证据上报人类校准）；若需大幅返工则追加子 Phase 或封轨另起。
   - 通过后取**最后一次已验代码 commit** 的 7 位 SHA，在 `plan.md` 该 Phase 末补简洁交接快照（改动面 / 接口变化 / 下阶段暗坑）、持久证据锚点（命令/退出码与 1 行摘要）与 `[checkpoint: <sha>]`，单独提交 `plan.md`（**严禁 `--amend` 已验代码 commit**）。默认直接推进下一 Phase，上下文偏重时再提示清屏开新窗。
2. **Final Phase**：直接切入 `kratos-review`，由独立冷上下文完成全轨 6 轴审查并交人类终局签字。
