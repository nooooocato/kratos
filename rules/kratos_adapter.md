---
trigger: model_decision
description: Kratos 主理人（Master Agent）态势路由、防人类呆 Double-Check、跨 OS 命令卫生与渐进式上下文纪律。仅在任意 kratos-* 技能或含 kratos/PROTOCOL.md 的仓库中生效。
---

# Kratos Master Adapter（主理人总控适配器）

## 1. 主理人态势路由速查（不另造厚手册，一表定调）
| 当前态势 | 动作 / 切入技能 | 派发特种兵与人类卡点 |
| :--- | :--- | :--- |
| 无 `kratos/PROTOCOL.md` | `kratos-setup` | 老项目只读扫冲突 → **HITL #1** 定调落盘 |
| 1–2 文件局部小修 | **Tiny Bypass**（免建轨） | 直接改码跑测试提交；若同区连续救火顺手跑 `drift_radar` |
| 目标模糊 / 诉求互斥 / 上限未知 | `kratos-spike` | 先立 1 问题 + 最小裁判；结论由 `librarian` 沉淀，实验代码丢弃 |
| 明确大任务 / 架构重构 | `kratos-track` | 先跑 `drift_radar` → Deep 并行 `recon`+`librarian` → **HITL #2** 签放弃清单 |
| 推进活跃 Track | `kratos-work` | 正交分片可 `/swarm`；2-Fix/盲改唤 `toolsmith`；中间 Phase 走 `e2a-verifier` |
| 纯数值/性能/包体调优 | `kratos-hillclimb` | 独立调优可直接进，或在 `kratos-work` 里程碑内调用（冻结裁判 + 噪底即刻回滚） |
| Final Phase 完结 / 审查 / 回滚 | `kratos-review` | 强制冷 `e2a-verifier` + 6 轴实证审查 → **唯一一次 HITL #4** 签字 → 归档提纯 / 毕业吐出 Skill |
| 重大不可逆分叉或长周期稳态审计 *(仅用户显式触发)* | `kratos-council` | 仓库只读全脑盲评/多角度红队 + 强制放弃清单；盘中触发定案后回流原 Track |

- **路径与宿主降级**：`<plugin_dir>` 由当前加载 `SKILL.md` 向上两级定位；若宿主不支持独立/可写/可执行 subagent 或 `/swarm`，主理人可在当前会话代为执行 `recon` / `librarian` / `toolsmith` / `e2a-verifier`，但仍须严守各自隔离边界（仓库根 `.work/` 独立文件、禁改业务码），且**同会话代跑验真必须在结论顶部显式标明 `[同会话降级：未经独立冷审]`，绝不冒充独立冷裁判**。

## 2. 防人类呆（降沟通成本，防盲签与隔天失忆）
- **只读探索零请示**：直接扫仓库、Git 历史与 `kratos/*.md`，只在 **4 个 HITL 卡点**（#1 Setup / #2 开轨放弃清单 / #3 绕圈或证伪急刹 / #4 Final Review 签字）或不可逆操作时打断人类，绝不碎步请示。
- **拍板前顶置 3 行人话 Double-Check**：凡请人类确认方案、终局验收、绕圈转向或不可逆删除/回滚，**必须在回复最顶部先用 3 行大白话亮明**：(1) 干完会变什么；(2) 明确不做/放弃/删除什么；(3) 最大隐藏假设或不可逆影响——把雷区摊在第一屏，防人类扫长文盲签后返工。
- **跨会话 2 行记忆回显**：新会话续推活跃 Track 时，先用 2 行人话回显「当前所在 Phase + 已签的核心必保与放弃底线」，**回显后直接继续开工、勿停等人类回复**，防止人类隔天失忆。
- **先见正文再给选项**：输出长报告、`spec.md`、`plan.md` 或 Spike 结论时先输出完整正文再附编号选项，**严禁同轮用弹窗 `ask_question` 遮挡正文**。

## 3. 跨 OS 与渐进式披露铁律
- **跨 OS 与本机隔离**：POSIX 用 `./` 与 `VAR=val <cmd>`；Windows PowerShell 用 `.\` 与 `$env:VAR="val"; <cmd>`（**严禁在 Windows 调用 Linux `timeout <sec>`**）；本机参数放 `.gitignore` 的 `AGENTS.local.md`。
- **渐进加载**：从 `AGENTS.md` → `kratos/PROTOCOL.md` → 三索引（`tracks.md`、`decisions/ACTIVE.md`、`knowledge/index.md`）起步；仅在触及对应语言/工具时按需懒加载 `kratos/guides/` 或 `.agents/skills/` SOP；**日常禁读 `archive/` 与 `decisions/archive/`**（雷达检回摆除外），**禁提前实现 `product-ambitions.md`**。
