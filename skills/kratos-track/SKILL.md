---
name: kratos-track
description: >-
  规划新大任务或架构重构、拆解需求矛盾并落盘 Tier-3 spec.md 与结果里程碑 plan.md 时使用；
  1-2 文件小修直接走 Tiny Bypass，方向未明先走 kratos-spike。
---

# Kratos Track（绕圈体检 + 矛盾拆弹 + 契约落盘）

**核心反模式**：顺从人类的矛盾诉求，靠叠加一堆新控制器和开环阈值假装“A 和 B 我全都要”，最后半途推倒重来。

## 1. 启动体检：L0 加载 + Git 绕圈雷达
1. 读取 `kratos/PROTOCOL.md`、`tracks.md`、`decisions/ACTIVE.md`、`knowledge/index.md`（按标签点开相关知识卡）以及 `product.md` / `product-ambitions.md`（仅参照防焊死，禁当期抢跑）。
2. **先跑外部绕圈雷达**：执行 `python <plugin_dir>/scripts/drift_radar.py --repo .`（若 `kratos/tracks.md` 顶部记有 `radar_since_sha`，一并传 `--since-sha <sha>`；**注意：退出码 `2` 表示命中 `STAT_OUTLIER` 而非脚本报错**，`0`=CLEAN，`1`=参数/环境错；雷达同时压缩输出 Top 热点、`[Stale?]` 过期知识卡与非 `GRADUATED-` 否决清单供语义自查；脚本不可用则按 `PROTOCOL.md §3` 用近 14 天 `git log` 与 `decisions/archive/` 自查）。
3. **命中 `PROTOCOL.md §3` 任一绕圈信号立即急刹（HITL #3）**：若雷达报 `STAT_OUTLIER` 或新需求与否决清单发生语义回摆且无新证伪实测，把 Git 与旧否决事实摆上桌面，**暂停建轨**，要求人类四选一：
   - (a) 书面签**放弃清单**砍需求；
   - (b) 转 `kratos-spike` 先造观测裁判；
   - (c) 给出新实测数据推翻旧前提；
   - (d) **语义核销放行**：确认为已批准回滚、正常高频拆轨或本轨正是定向重构该热点，亮明边界后显式放行。
   - 结案后将风暴末尾（**建轨提交之前**）的 `HEAD` SHA 记入 `kratos/tracks.md` 顶部 `<!-- radar_since_sha: <sha> -->`。

## 2. 四档分流与只读摸底
- **Tiny Bypass**：1–2 文件局部小改 -> 停建 Track，直接改码 + 跑测试 + 提交。
- **Spike**：目标模糊或关键物理/视觉假设未验证 -> 立刻转 `kratos-spike`，绝不硬建正式轨。
- **Fast Track**：边界清晰、熟悉模块 -> 直接跳过刮研进入第 3 节。
- **Deep Track**：陌生耦合、跨模块或高品味敏感 ->
  - 先派独立代理按 `<plugin_dir>/references/specialists/recon.md` 摸底落盘 `.work/recon.md`（纯只读沙箱返回正文由主线落盘；未见摸底不拆方案）；若同时需要沉淀领域文献/标准，可在同一轮**并行**拉起 `<plugin_dir>/references/specialists/librarian.md` 蒸馏 1–2 张事实卡进 `kratos/knowledge/`，供后续轻量执行模型复用；
  - 若暴露重大架构分叉，提示人类是否先开 `kratos-council`。

## 3. 人类矛盾拆弹（Human-in-the-Loop #2）
不要走 20 问问卷。如果需求与解法唯一清晰，直接出草案，**绝不凑假陪跑方案**；否则只发 **1 批（1–3 个）高杠杆问题**，专拆两类冲突：
- **需求互斥**：明确指出“保 A 会牺牲什么”，逼人类签清 **「必保清单」+「放弃清单（Sacrifice List）」**。
- **解法真分叉（且不开 `council`）**：仅当 `recon` 暴露 `>=2` 条真实互斥路线时，并列 **2 条路线**（各附必删旧路径与放弃项）交人类拍死一条；**严禁单模型无红队强行 `Mixin & Cook` 缝合两套机制**。
- 绝不默认前序未勾掉的门禁已通过；未结门禁显式结转进新 `spec.md`。

## 4. 落盘 `spec.md` 与结果里程碑 `plan.md`（含防盲签确认与 `Drain` 切点）
请人类确认 `spec.md` / `plan.md` 草案前，**先在顶部输出 3 行人话 Double-Check**：
1. 干完交付什么；
2. 明确放弃或删除什么；
3. 最大假设或风险边界——**若本轮雷达输出了已核销热点、与本轨相关的 `[Stale?]` 知识卡或非空否决清单，必须在此公开点名热点、澄清未踩旧否决前提及过期卡处置方式，严禁静默吞掉警告**。

确认后再写入 `kratos/tracks/<slug>_YYYYMMDD/`（含 `spec.md`、`plan.md`）并更新 `kratos/tracks.md`：
- **`spec.md`（Tier-3 唯一动态阈值源）**：聚焦 5 块——目标与基线、必保需求与接口契约（含同期要删的旧路径，守 Zero Bonsai）、**明确放弃清单与禁止抢跑项**、唯一数值预算与外部裁判（`L0`–`L3`）+ Kill-Switch、以及 **3–5 个非排他「起始锚点」**（主改入口文件、命中 `DEC`/知识卡路径与显式禁改区，供下游冷启动起跑）。
- **`plan.md`（结果里程碑粒度）**：
  - **Phase 与拆轨上限**：按可独立回滚的 `2–5` 个 Phase 组织；若总范围跨 `>= 4` 个独立子系统或 `> 20` 条需求，默认拆为 2–3 条串行子轨（或在 `plan.md` 插入显式轨中人工复核点，防中间 Phase 自动放行把软品味偏差放大到终局）。
  - **Milestone 与架构红线**：每项写清**可观测结果、不变量与验证命令**（单任务限 `1–2` 子系统，不微操私有函数名）；向 `>=1,000L` 有状态控制器加分支前先排纯求解器抽取；**仅 `0`-caller 死码可提前删，活跃旧路径的退役必须与替代路径接线绑在同一原子 Milestone 内**；每 Phase 末留 `3 行交接快照` 槽位与 `[checkpoint]` 项。
- **跨轨决策入账（按需）**：若本轮 HITL #2 确立了跨 Track 生效的前瞻契约，同步写入 `kratos/decisions/ACTIVE.md`（守 `<=15` 上限，含 `Kill-Switch`）；被拍死否决的独立路线按 `kratos/decisions/archive/REJECTED-<mechanism-slug>.md` 落档防回摆。
- 提交 `chore(kratos): init track '<track_id>'`：**此处即 `Track -> Work` 的显式 `Drain` 切点**——Deep Track 或计划换轻量/高速模型 Rush 时，推荐清屏开新会话直接接 `kratos-work`（卸掉 `product-ambitions`、旧否决与 `recon` 残影）；Fast Track 可直接续推。
