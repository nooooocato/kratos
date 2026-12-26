---
name: kratos-track
description: >-
  规划新大任务、架构重构或拆解逻辑需求矛盾，落盘 Tier-3 spec.md 与结果里程碑 plan.md 时使用；
  1-2 文件小修/零契约机械同步走 Tiny Bypass，目标未明或物理上限/瓶颈未知先走 kratos-spike。
---

# Kratos Track（绕圈体检 + 矛盾拆弹 + 契约落盘）

**核心反模式**：顺从矛盾诉求，靠叠加新控制器和开环阈值假装“A 和 B 我全都要”，最后半途推倒重来。

## 1. 启动体检：L0 加载 + Git 绕圈雷达
1. 按 `PROTOCOL.md §1` 加载 L0 与相关 L1（含 `BACKLOG.md` 扫待吸收项；涉交互/状态轨加读 `journeys.md`；`product-ambitions.md` 仅参照防焊死）。
2. 跑外部雷达：`python -B <plugin_dir>/scripts/drift_radar.py --repo .`（`tracks.md` 记有 `radar_since_sha` 则附 `--since-sha <sha>`；`exit 2 = STAT_OUTLIER` 非脚本报错，另留意其 `BACKLOG.md` 额度与 `PROTOCOL.md §5` 缺口提示；无脚本则查近 14 天 `git log` 与 `decisions/archive/`）。
3. **命中 `PROTOCOL.md §3` 绕圈或语义否决回摆即停机（HITL #3）**：亮出 Git 与旧否决事实，请人类四选一：
   - (a) 书面签**放弃清单**砍需求；(b) 转 `kratos-spike` 先造裁判；(c) 给新实测推翻旧前提；(d) 确认为已批准回滚/已知重构热点，亮明边界显式放行。
   - 结案后将风暴末尾（建轨提交前）的 `HEAD` SHA 记入 `kratos/tracks.md` 顶部 `<!-- radar_since_sha: <sha> -->`。

## 2. 三档分流与按需摸底
- **Tiny Bypass / Spike**：按 `PROTOCOL.md §2` 直走，不硬建正式轨。
- **Track（按需只读摸底）**：
  - 边界清晰且熟悉模块：跳过摸底直进 §3 落盘。
  - 涉及陌生耦合、跨 `>=3` 模块、零命中知识卡或高品味敏感域：按 `agy-models.md` 分档，先派只读 `recon.md`（快准轻档）摸底落盘 `.work/recon.md`，可同轮并行派 `librarian.md`（低幻觉档）沉淀领域知识卡；若暴露重大架构分叉，提示是否先开 `kratos-council`。

## 3. 矛盾拆弹（HITL #2）
需求与解法唯一清晰时直接出草案，不凑假陪跑方案；否则只发 1 批高杠杆问题专拆两类冲突：
- **需求互斥与 UB 拆弹**：讲清“保 A 牺牲什么”，签清**必保清单 + 放弃清单（Sacrifice List）**；涉交互/状态变更顺手对齐关键旅程、跨入口同步与重启语义，事前消 UB。
- **解法真分叉（不开 `council` 时）**：并列 2 条真实互斥路线（各附必删旧路径与放弃项）拍死一条，**禁止单模型无红队强行缝合两套机制**。
- **未结门禁与验证地基显性化**：不默认前序未勾门禁已过，显式结转入 `spec.md`，并对照 `§5` 把缺口摆上桌面：
  - 非纯文档轨的 `L0`/`L1`（契约测试 + `tech-stack.md §2` 模块边界守卫）须编入首个前置 Milestone 并回写 `§5`，不可放弃；
  - 遇到 `[TBD: bootstrap]` 或缺少验证工具时，先提出「工作区隔离安装 + 严密门禁」清单请人类拍板入 M0（`L2` 版本锁/严 Lint 老仓先基线接入；涉 GUI/渲染/仿真/复杂状态机评估是否加 `L1.5`；骨架成型后补独立低熵 `L4`）——只有人类明确拒绝安装时才签放弃清单，禁止预铺 `0`-caller 盆景或拖到验真才撞 `Blocked`。

## 4. 落盘 `spec.md` 与 `plan.md`（含 `Drain` 切点）
- **拍板前顶置人话摘要**：按 `PROTOCOL.md §4` 给 Double-Check；若拟在 `kratos-work` 启用 `/swarm`，同轮按 `agy-models.md` 列出 `分片/合流/裁判 → 模型×档位`、各分片「独立红锁 / 低风险直出」分流及按需骨架/黑盒槽位过目拍板。
- **雷达异常公开澄清**：若雷达本轮输出了已核销热点、关联 `[Stale?]` 知识卡，或**与本轨语义相关的历史否决项**，须在此澄清（无关旧否决免复述）。
- 确认后落盘 `kratos/tracks/<slug>_YYYYMMDD/` 并更新 `tracks.md`：
  - **`spec.md`（Tier-3 唯一动态阈值源）**：写清目标与基线、必保契约与同期必删旧路径、涉交互轨的**受影响旅程与预期态**、**放弃清单与禁抢跑项**、唯一数值预算与外部裁判（`L0`–`L4`）+ Kill-Switch，及少量**非排他起始锚点**（主改入口、命中知识卡与禁改区）。
  - **`plan.md`（结果里程碑粒度）**：
    - **单轨聚焦**：按可独立回滚的 Phase 组织（优先 1–2 个聚焦 Phase）；横跨 `>=2` 条可独立交付验收的子系统时，默认在 HITL #2 拆为串行短 Track 逐一交付归档并清屏。
    - 每个 Milestone 写清可观测结果、不变量、风险档位（「独立红锁」或「低风险直出」，与 `red-tester.md` 一致）与验证命令；**仅 `0`-caller 死码可先删，活跃旧路径退役须与替代接线绑在同一原子 Milestone**。
    - 涉交互 Phase 按 `PROTOCOL.md §4` 写明驱动、隔离数据与实态回读（缺驱动按 §3 入前置 Milestone 派 `toolsmith.md` 或签放弃）；每 Phase 末留快照与 `[checkpoint]`。
- **收口提交**：前瞻契约入 `ACTIVE.md`，否决路线入 `decisions/archive/REJECTED-<slug>.md`；按 `§4` 同步 `BACKLOG.md`（移吸收项、补近期非 `[Horizon]` 项）；提交 `chore(kratos): init track '<id>'`。重摸底后或换轻模型推荐清屏开新窗接 `kratos-work`。
