---
name: kratos-track
description: >-
  规划新大任务或架构重构、拆解需求矛盾并落盘 Tier-3 spec.md 与结果里程碑 plan.md 时使用；
  1-2 文件小修直接走 Tiny Bypass，方向未明先走 kratos-spike。
---

# Kratos Track（绕圈体检 + 矛盾拆弹 + 契约落盘）

**核心反模式**：顺从矛盾诉求，靠叠加新控制器和开环阈值假装“A 和 B 我全都要”，最后半途推倒重来。

## 1. 启动体检：L0 加载 + Git 绕圈雷达
1. 按 `PROTOCOL.md §1` 加载 L0 与相关 L1（含 `BACKLOG.md` 扫待吸收项；涉交互/状态轨按需加读 `journeys.md`；`product-ambitions.md` 仅参照防焊死）。
2. 跑外部雷达：`python <plugin_dir>/scripts/drift_radar.py --repo .`（若 `tracks.md` 记有 `radar_since_sha` 则附 `--since-sha <sha>`；`exit 2 = STAT_OUTLIER` 非脚本报错，另留意其输出的 `BACKLOG.md` 额度与 `PROTOCOL.md §5` 缺口提示；无脚本则查近 14 天 `git log` 与 `decisions/archive/`）。
3. **命中 `PROTOCOL.md §3` 绕圈或语义否决回摆即停机（HITL #3）**：亮出 Git 与旧否决事实，请人类四选一：
   - (a) 书面签**放弃清单**砍需求；(b) 转 `kratos-spike` 先造裁判；(c) 给新实测推翻旧前提；(d) 确认为已批准回滚/已知重构热点，亮明边界显式放行。
   - 结案后将风暴末尾（建轨提交前）的 `HEAD` SHA 记入 `kratos/tracks.md` 顶部 `<!-- radar_since_sha: <sha> -->`。

## 2. 四档分流与按需摸底
- **Tiny Bypass / Spike / Fast Track**：按 `PROTOCOL.md §2` 直走（不硬建正式轨、不走多余摸底）。
- **Deep Track**（陌生耦合/高品味敏感）：按 `<plugin_dir>/references/agy-models.md` 分档（默认限 Gemini 系列），先派只读 `recon.md`（快准轻档）摸底落盘 `.work/recon.md`，可同轮并行派 `librarian.md`（低幻觉档）沉淀领域知识卡；若暴露重大架构分叉，提示是否先开 `kratos-council`。

## 3. 矛盾拆弹（HITL #2）
需求与解法唯一清晰时直接出草案，不凑假陪跑方案；否则只发 1 批高杠杆问题专拆两类冲突：
- **需求互斥与 UB 拆弹**：讲清“保 A 牺牲什么”，签清 **必保清单 + 放弃清单（Sacrifice List）**；涉交互/状态变更顺手对齐关键旅程、跨入口同步与重启语义，事前消 UB。
- **解法真分叉（不开 `council` 时）**：并列 2 条真实互斥路线（各附必删旧路径与放弃项）拍死一条，**禁止单模型无红队强行缝合两套机制**。
- 不默认前序未勾门禁已通过，未结门禁显式结转入新 `spec.md`。
- **裁判与驱动缺口显性化**：对照 `PROTOCOL.md §5` 门禁契约（含 `drift_radar` 标出的缺口与 `N/A (<reason>)` 过期项）及本轨交互驱动需求向人类亮明：非纯文档轨的 `L0`/`L1` 须编入首个前置 Milestone 落地回写 §5（不可签放弃清单）；`L2`–`L4` 或交互驱动编入前置 Milestone 或签入「放弃清单」，禁拖到验真期撞 `Blocked`。

## 4. 落盘 `spec.md` 与 `plan.md`（含 `Drain` 切点）
请人类确认前先在顶部给简洁人话 Double-Check（见 `PROTOCOL.md §4`；拟在 `kratos-work` 启用 `/swarm` 并行分片时，顺带按 `<plugin_dir>/references/agy-models.md` 列出 `分片/合流/裁判 → 模型×档位` 及各分片「独立红锁 / 低风险直出」分流，并在 `plan.md` 标明按需接口骨架与可选外边界黑盒测试槽位同轮过目拍板）；**若雷达本轮输出了已核销热点、关联 `[Stale?]` 知识卡或非空否决清单，须在此公开澄清，不静默吞警告**。确认后落盘 `kratos/tracks/<slug>_YYYYMMDD/` 并更新 `tracks.md`：
- **`spec.md`（Tier-3 唯一动态阈值源）**：写清目标与基线、必保契约与同期要删的旧路径、涉交互轨的**受影响旅程与预期态**、**放弃清单与禁抢跑项**、唯一数值预算与外部裁判（`L0`–`L4`，新建裁判待前置 Milestone 落地可跑后再回写 `PROTOCOL.md §5`）+ Kill-Switch、以及少量**非排他起始锚点**（主改入口、命中知识卡与禁改区）。
- **`plan.md`（结果里程碑粒度）**：
  - **单轨聚焦原则**：按可独立回滚的 Phase 组织（单轨优先保持 1–2 个聚焦 Phase）。若需求横跨 ≥2 条可各自独立交付验收的子系统或产品线，**默认在 HITL #2 拆为多条串行短 Track 逐一交付归档并清屏**（防单轨膨胀触发长会话上下文腐化与跨线拖累），仅在人类显式要求捆绑或存在不可拆的原子耦合时合为一轨。
  - 每个 Milestone 写清可观测结果、不变量、风险档位（标清「独立红锁」或「低风险直出」，与 `red-tester.md` 边界一致）与验证命令（不微操私有函数名）；**仅 `0`-caller 死码可先删，活跃旧路径的退役须与替代接线绑在同一原子 Milestone**。
  - 涉交互 Phase 须按 `PROTOCOL.md §4` 明确操作驱动、隔离测试数据与实态回读/输出证据目标（缺驱动按 §3 置为前置 Milestone 并可派 `toolsmith.md` 落地，或签入「放弃清单」）；每 Phase 末留交接快照与 `[checkpoint]` 槽位。
- 按需将跨轨前瞻契约入 `ACTIVE.md`，被拍死路线入 `decisions/archive/REJECTED-<slug>.md`；按 `PROTOCOL.md §4` 从 `BACKLOG.md` 移出本轨吸收项并补记延后的近期非 `[Horizon]` 项；提交 `chore(kratos): init track '<id>'`。Deep 轨或准备换轻量模型 Rush 时，推荐在此清屏开新会话接 `kratos-work`。
