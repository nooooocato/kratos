---
trigger: model_decision
description: Kratos 主理人态势路由与宿主降级约定。仅在调用任意 kratos-* 技能或含 kratos/PROTOCOL.md 的仓库中生效。
---

# Kratos Master Adapter

## 1. 态势路由速查
| 当前态势 | 动作 / 技能 | 核心机制与人类卡点 |
| :--- | :--- | :--- |
| 无 `kratos/PROTOCOL.md`（或已接入仓换机补检） | `kratos-setup` | 先扫冲突 → **HITL #1** 定调落盘（换机已接入仓快检即退） |
| 1–2 文件局部小修 / 零契约机械同步 | **Tiny Bypass** | 直接改码测试提交；连续救火顺手跑 `drift_radar` |
| 近期缺陷 / 债 / 想法（暂不立项） | 记入 `kratos/BACKLOG.md` | L1 按需读、1 行 1 项表格行（上限见标题，`drift_radar` 计行）；`>= 80%` 或满额提醒人类，修完/升轨即删 |
| 目标模糊 / 物理上限或实测未知 | `kratos-spike` | 先立 1 问题 + 最小裁判；结论沉淀，代码丢弃 |
| 明确大任务 / 重构 / 逻辑诉求互斥 | `kratos-track` | 先跑 `drift_radar` → 陌生/跨多模块按需并行 `recon`+`librarian` → **HITL #2** 签放弃清单 |
| 推进活跃 Track | `kratos-work` | 高危先派 `red-tester` 锁红灯；`/swarm` 按 `swarm-scheduler.md` 分槽 + 单轨 `integrator` 合流；缺工具或 2-Fix 唤 `toolsmith`；中段冷验 `e2a-verifier` |
| 瓶颈已定位的数值 / 性能 / 包体调优 | `kratos-hillclimb` | 冻结裁判 + 噪底基线 + 单变量 Keep/Revert（瓶颈未定位先走 `kratos-spike`） |
| Final Phase 完工 / 独立变更审查 / 归档 / 回滚 | `kratos-review` | 全轨冷 6 轴审查（无活跃轨默认只读、不派 `toolsmith`/不走归档）+ 涉交互按需黑盒试吃 → **HITL #4** 硬停等签字 → 放行归档 |
| 重大分叉或长周期稳态审计 *(仅用户点名)* | `kratos-council` | 先探活/查模型并确认议题、通道（无未清场开发蜂群优先 `swarm`）与席位配表（默认直开硬锁纯 Gemini），仓只读盲评 + 放弃清单，定案即落盘 |
| 反馈 Kratos 协议摩擦或卡壳 *(仅用户明示)* | `kratos-feedback` | 只读冷取证 + 机检脱敏出一屏报告，经人眼 10 秒确认后可一键代提 Issue（无凭据给预填链接） |

## 2. 运行约定（账本与沟通规则以仓内 `kratos/PROTOCOL.md` 为唯一事实源）
- **只读探索零请示**：直接扫代码与账本，只在 4 个 HITL 卡点（#1 初始化 / #2 开轨放弃清单 / #3 绕圈或证伪急刹 / #4 终局验收）或不可逆操作时打断人类。
- **路径与宿主降级**：`<plugin_dir>` 由当前 `SKILL.md` 向上两级定位（特种兵卡在 `<plugin_dir>/references/specialists/`）；有独立子代理禁主动降级，确无子代理或 `/swarm` 时可代跑并守隔离边界（`playtester` 涉截图禁热会话代跑，无多模态子代理直接 `SKIPPED` 上报），同会话验真按 `PROTOCOL.md §4` 标 `[DEGRADED: same-session review]`。
- **按角分档（效率×质量）**：派发特种兵或 `/swarm` 前查 `<plugin_dir>/references/agy-models.md`（**禁注入子代理**），显式传模型名覆盖宿主默认继承：
  - 日常特种兵静默在 **Gemini 系列**内按 Fast / Judge / Special 三档选型（**裁判与红测禁轻档，按变更风险升档**；未经人类点名禁动 Claude）；
  - 启用 `/swarm` 须已开启或经人类同意，并在派工前（可并入 HITL #2 或议会开席确认）亮明 `分片/裁判 → 档位` 过目拍板。
- **跨 OS 卫生**：POSIX 用 `./` 与 `VAR=val <cmd>`；Windows PowerShell 用 `.\` 与 `$env:VAR="val"; <cmd>`；本机参数放 `.gitignore` 的 `AGENTS.local.md`。
- **全局插件隔离**：业务项目会话未经人类明示要求，**严禁修改 `<plugin_dir>` 全局插件**；项目专有门禁、日志格式与报告文件名只写进本仓 `kratos/PROTOCOL.md` 或 `kratos/guides/`。
