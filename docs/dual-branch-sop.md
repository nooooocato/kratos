# 双分支独立 Worktree 安全并行与解冲突 SOP

> **定位**：当你在同一仓库内希望同时推进 **2 条独立功能 Track** 时使用（最多 2 条，禁满天飞）；相比单轨内开 `/swarm` 拆多写手每 20 分钟在 `integrator` 撞车，本 SOP 让每条分支由 **1 个带完整 `agy-fast` MCP 与热缓存的单写手** 一气呵成跑绿，整条功能交工时才合一次。

---

## 一、准入判定（开工前只问 1 个问题）

**这两条 Track 会不会同时大改同一个核心数据结构 / 公共接口签名？**
- **会** → 老老实实串行推进（先吃满“Phase 级单主热跑”提速红利），绝不硬并。
- **不会**（即便可能顺手碰到同一个路由表、注册表、配置文件或 `kratos/tracks.md`）→ 可并行！

---

## 二、开双 Worktree（各自独立施工）

从洁净主干（假设 `main`）各自拉出独立目录，物理隔离编译缓存与文件修改：

```powershell
git worktree add ../<repo>-wt-a -b feat/track-a main
git worktree add ../<repo>-wt-b -b feat/track-b main
```

- **分支 A、分支 B 各自开 1 个独立会话推进**（均保留完整 MCP 与增量构建缓存），**并行施工期间均禁归档与覆写共享账本**（`product.md`/`tech-stack.md`/`ACTIVE.md`/`BACKLOG.md`/`archive/index.md`），A 先走完冷审与 HITL-4 放行合入 `main` 并归档；B 完工先停 `[R]`，待 A 进 `main` 后再合流。
- **快车道优先原则**：施工期间 **A 与 B 互不拉代码**。

---

## 三、后合分支 B 的安全 4 步合流 SOP（全交 AI 执行，不绕过冷审与 HITL-4）

当 A 已合入 `main` 并完成归档、B 也完成自身施工后，在 B 的 Worktree 执行：

### Step 1｜先打“后悔药”快照（零心理负担）
```powershell
git tag backup/pre-merge-track-b HEAD
```
*(若后续解冲突解乱，随时 `git merge --abort` 或 `git reset --hard backup/pre-merge-track-b` 无损复原。)*

### Step 2｜用 `git merge main`，**绝不用 `git rebase main`**
```powershell
git merge main
```
- **为什么禁 `rebase`**：`rebase` 会把 B 的历史提交逐个撞冲突，极易把 AI 和人都绕晕；`merge main` 只需一次性解最终态冲突。

### Step 3｜冲突二分裁决（AI 自治 vs 10 秒叫人）
- **机械冲突 → AI 直接双方保留**：
  - `import` 排序、路由/注册表各追加一行、同一文件不同函数的新增、依赖锁文件重新生成。
- **语义冲突与受保护文件 → AI 立刻停手，交人类 10 秒拍板**：
  - A 和 B 改了**同一个函数的同一段核心逻辑**且业务意图打架；
  - **任何 `[red_lock]` 锁定测试文件或共享 `kratos/` 治理账本发生冲突**（严禁静默自动合并或篡改锁测 OID）。

### Step 4｜合后冷审 + HITL-4 放行 → 合回 `main` 归档清场
1. 在 B 的合后 `HEAD` 上跑 **独立冷 `kratos-review`**（`verify_scope.py --repo . --base main --locks-from-plan <plan_B.md>` + `L0`–`L3`，只审 `main..HEAD` 防把 A 的 diff 混入 B）并停等 **HITL-4 人类签字**；
2. 签字放行后合回 `main`、按 `PROTOCOL.md §4.5` 归档提纯并清理临时 Worktree 与后悔药标签：
```powershell
# 回到主仓 main
git merge --no-ff feat/track-b
# 完成 Track B 归档提交后清场
git worktree remove ../<repo>-wt-b
git branch -d feat/track-b
git tag -d backup/pre-merge-track-b
```
