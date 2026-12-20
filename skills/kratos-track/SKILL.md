---
name: kratos-track
description: >-
  规划新大任务或架构重构、拆解需求矛盾并落盘 Tier-3 spec.md 与结果里程碑 plan.md 时使用；
  1-2 文件小修直接走 Tiny Bypass，方向未明先走 kratos-spike。
---

# Kratos Track（绕圈体检 + 矛盾拆弹 + 契约落盘）

**核心反模式**：顺从矛盾诉求，靠叠加新控制器和开环阈值假装“A 和 B 我全都要”，最后半途推倒重来。

## 1. 启动体检：L0 加载 + Git 绕圈雷达
1. 按 `PROTOCOL.md §1` 加载 L0 与相关 L1（`product-ambitions.md` 仅参照防焊死）。
2. 跑外部雷达：`python <plugin_dir>/scripts/drift_radar.py --repo .`（若 `tracks.md` 记有 `radar_since_sha` 则附 `--since-sha <sha>`；`exit 2 = STAT_OUTLIER` 非脚本报错，其余见 `--help`；无脚本则查近 14 天 `git log` 与 `decisions/archive/`）。
3. **命中 `PROTOCOL.md §3` 绕圈或语义否决回摆即停机（HITL #3）**：亮出 Git 与旧否决事实，请人类四选一：
   - (a) 书面签**放弃清单**砍需求；(b) 转 `kratos-spike` 先造裁判；(c) 给新实测推翻旧前提；(d) 确认为已批准回滚/已知重构热点，亮明边界显式放行。
   - 结案后将风暴末尾（建轨提交前）的 `HEAD` SHA 记入 `kratos/tracks.md` 顶部 `<!-- radar_since_sha: <sha> -->`。

## 2. 四档分流与按需摸底
- **Tiny Bypass / Spike / Fast Track**：按 `PROTOCOL.md §2` 直走（不硬建正式轨、不走多余摸底）。
- **Deep Track**（陌生耦合/高品味敏感）：先派只读 `recon.md` 摸底落盘 `.work/recon.md`，可同轮并行派 `librarian.md` 沉淀领域知识卡；若暴露重大架构分叉，提示是否先开 `kratos-council`。

## 3. 矛盾拆弹（HITL #2）
需求与解法唯一清晰时直接出草案，不凑假陪跑方案；否则只发 1 批高杠杆问题专拆两类冲突：
- **需求互斥**：讲清“保 A 牺牲什么”，签清 **必保清单 + 放弃清单（Sacrifice List）**。
- **解法真分叉（不开 `council` 时）**：并列 2 条真实互斥路线（各附必删旧路径与放弃项）拍死一条，**禁止单模型无红队强行缝合两套机制**。
- 不默认前序未勾门禁已通过，未结门禁显式结转入新 `spec.md`。
- **裁判与驱动缺口显性化**：若 `PROTOCOL.md §5` 存在 `[待骨架轨补齐]` 或缺失 `L2`/`L3`/`L4`（且未标 `不适用`、本轨非纯文档），或本轨涉及 UI/CLI/API 或有状态交互却缺少工作区隔离验证驱动（dev 依赖 / `.venv` / 非发布黑盒脚本），在此向人类亮明——将安装驱动与落地可重跑裁判编入首个前置 Milestone（落地可跑后由 `kratos-work` 回写 `PROTOCOL.md §5`），或明确签入「放弃清单」，禁静默跳过、混入生产依赖/全局安装或拖到验真期撞 `Blocked`。

## 4. 落盘 `spec.md` 与 `plan.md`（含 `Drain` 切点）
请人类确认前先在顶部给简洁人话 Double-Check（见 `PROTOCOL.md §4`）；**若雷达本轮输出了已核销热点、关联 `[Stale?]` 知识卡或非空否决清单，须在此公开澄清，不静默吞警告**。确认后落盘 `kratos/tracks/<slug>_YYYYMMDD/` 并更新 `tracks.md`：
- **`spec.md`（Tier-3 唯一动态阈值源）**：写清目标与基线、必保契约与同期要删的旧路径、**放弃清单与禁抢跑项**、唯一数值预算与外部裁判（`L0`–`L4`，新建裁判待前置 Milestone 落地可跑后再回写 `PROTOCOL.md §5`）+ Kill-Switch、以及少量**非排他起始锚点**（主改入口、命中知识卡与禁改区）。
- **`plan.md`（结果里程碑粒度）**：
  - 按可独立回滚的若干 Phase 组织；若总范围跨多个独立子系统或需求过重，默认拆为串行子轨（或设轨中人工复核，防中间 Phase 自动放行把偏差放大到终局）。
  - 每个 Milestone 写清可观测结果、不变量与验证命令（不微操私有函数名）；**仅 `0`-caller 死码可先删，活跃旧路径的退役须与替代接线绑在同一原子 Milestone**；涉及 UI/CLI/API 或有状态交互的 Phase 须明确真实用户操作驱动、隔离测试数据与证据目标（持久化状态须先重载再经程序导出/查询/界面回读断言；无状态 CLI/只读 UI 核验真实输入→输出/渲染产物；缺驱动则按 §3 置为首个前置 Milestone 安装，确需延后须签入「放弃清单」）；每 Phase 末留交接快照与 `[checkpoint]` 槽位。
- 按需将跨轨前瞻契约入 `ACTIVE.md`，被拍死路线入 `decisions/archive/REJECTED-<slug>.md`；同步从 `BACKLOG.md` 移出本轨吸收的条目并更新顶部计数；本轨延后的近期非 `[Horizon]` 项可按需补记入 `BACKLOG.md`（守上限 `<= 30`）；提交 `chore(kratos): init track '<id>'`。Deep 轨或准备换轻量模型 Rush 时，推荐在此清屏开新会话接 `kratos-work`。
