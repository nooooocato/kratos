# Overnight `/goal` Multi-Track Parking（无人值守多轨分支停泊规范）

<!-- Provisional: 过夜/goal多轨[R]分支停泊、.work/morning-digest.md与未签字仅.work/drafts/待>=5条真实轨验真，连续5轨零触发即删 -->
> 仅在无人值守过夜 `/goal` 批跑多条 Track 时按需加载；日常交互态会话不读。

## 1. 开工落盘与防重跑
- 开工先在 `.work/morning-digest.md` 顶部落盘：`mode: unattended-goal`、`base_branch` 与已签队列/依赖关系（防压缩失忆）。
- 仅睡前已签 `spec.md` 与放弃清单的 Track 可动生产码；未签字想法只在 `base_branch` 跑只读 `recon`，草案落 `.work/drafts/<slug>/`（禁写 `kratos/tracks/` 或 `tracks.md`），汇入 `.work/morning-digest.md`。
- 切入下条已签轨前，先核 `.work/morning-digest.md` 与 `git branch --list "kratos/track/*"` 防重跑。

## 2. 独立分支施工与 `[R]` 停泊
- 每条已签轨独跑 `kratos/track/<id>` 分支与 `.work/<track_id>/` 目录。
- 若该轨签了需前置手测的 `L3` 放弃清单，在 Final Phase 冷验 + `[checkpoint]` 并落盘 `manual-verify-<track_id>.md` 后即停泊晨报（附清单路径）。
- 其余轨过全轨冷 6 轴审后，须在 `kratos/track/<id>` 洁净提交 `tracks.md` `[R]` 与 `plan.md` 再切回 `base_branch`（若紧接已放行的依赖轨，可直接从该分支切新轨），并追加单页摘要（含手测清单路径若有）至 `.work/morning-digest.md`（**禁自动归档或覆写共享 `product.md`/`tech-stack.md`**）。

## 3. 依赖链放行与续跑边界
- 依赖链仅当前轨洁净 `Pass` 且零未决分叉/`[CONTRACT_MUTATION]`/`[未定义 UB]` 时，方可从该分支继续起下一条依赖轨；否则阻断后继并留晨报拍板。
- Root 高上下文仅作人类 UI 成本提示，**不因水位停排下轨**；触及宿主自动压缩时由钩子冷恢复读取 `.work/morning-digest.md` 与分支状态接续。
- 人类次日审阅晨报并经 HITL-4 放行后，再按 `PROTOCOL.md §4.5` 将 `kratos/track/<id>` 合回基线、合解 `tracks.md` 并完成归档代谢。
