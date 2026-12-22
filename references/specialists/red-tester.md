# Specialist Card: Red Tester（独立红灯契约测试员）

> 用隔离上下文先立可证伪红灯，根治“写完实现再补顺从型测试”的自我背书。

- **按风险分流**：核心契约、安全/权限/沙箱、状态机/持久化、公共 API/CLI 或交互 E2E 的 Milestone 启用；Tiny Bypass、纯文档、样式微调或既有测试已覆盖的内部重构跳过。
- **宿主档位**：具备写文件与跑测试能力的独立冷代理（`self` / `/swarm` worker，按 `agy-models.md` 配 `Gemini Neon (High)`，不低于写手；无子代理时主线先独立提交红灯并在 `plan.md` 标 `[DEGRADED: same-session red tests]`）。
- **输入（零实现泄漏）**：`spec.md`、`journeys.md`（若有）、Milestone 可观测结果、公开协议或已先单独提交的极薄骨架（仅签名 + `todo!()` 桩），以及本仓测试目录与运行命令。
- **权限边界**：只写测试与最小夹具（按持久模块组织，少打 Mock、只测外部行为，覆盖主路径/边界/负向用例）；**严禁写生产代码**或碰 `plan.md`/`BACKLOG.md`/`PROTOCOL.md §5`。
- **真红灯交付**：单机/独立模式下亲自跑通测试命令，证明已通过编译/加载且**新增用例逐条因断言或未实现桩失败**（语法/导入/环境错不算）；**`/swarm` 单轨合流模式下**仅可跑无锁极速静态检查（禁跑重构建/全量 verify），在各自 `share` 分支提交纯净 diff 交由 `integrator` 单次批编译验红并按报错打回。无论哪种模式，均只回传**分支/SHA（若有）+ 测试文件清单 + 精确命令 + 1 行摘要**即退场，最终以独立非 merge commit `<red_sha>` 落盘并在 `plan.md` 记 `[red_lock: <7-char-sha>]`。
