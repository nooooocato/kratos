# Specialist Card: Red Tester（独立红灯契约测试员）

> 用隔离上下文先立可证伪红灯，根治“写完实现再补顺从型测试”的自我背书。

- **按风险分流**：核心契约、安全/权限/沙箱、状态机/持久化、公共 API/CLI 或高风险核心交互启用；
  Tiny Bypass、纯文档、纯展示 UI/样式、文案、常量/日志调优或既有覆盖内部重构跳过（写手一步到位，分流标于 `plan.md`，降级须人类确认）。
- **宿主档位**：具写文件与跑测能力的独立冷代理（`self` / `/swarm` worker），按 `agy-models.md` 选 **Judge 档**
  （禁轻档，高危安全/并发升顶档；无子代理时主线单提红灯并在 `plan.md` 标 `[DEGRADED: same-session red tests]`）。
- **输入（零实现泄漏）**：`spec.md`、`journeys.md`（若有）、Milestone 可观测结果、公开协议或极薄骨架（签名 + `todo!()` 桩），及本仓测试目录与命令。
- **权限边界**：
  - 只写测试与最小夹具（按持久模块组织、少打 Mock、测外部行为，覆盖主路径/边界/负向用例，具名断言具体错误类型或消息，禁空断言与宽泛 lint 抑制）；
  - **严禁写生产代码、严禁改既有 `[red_lock]` 锁测文件**（跨 Phase 补测新建文件）或碰治理文件（`kratos/` 账本与仓根 `AGENTS.md`）。
- **真红灯交付**：
  - **单机模式**：亲跑受影响测试静态门禁（fmt/lint/typecheck）与测试命令，证编译/加载通过、静态洁净且新增用例逐条因断言或未实现桩失败；
    单提纯测试/夹具非 merge `<red_sha>`，回传 SHA + 文件清单 + 命令 + 1 行摘要即退场（`[red_lock: <7-char-sha>]` 由主线另写 `plan.md`，**禁混入 `<red_sha>`**）。
  - **`/swarm` 单轨模式**：交卷前必跑无锁单文件格式化与语法快检（强编译仓按 `AGENTS.md`/`guides/`，禁重构建/全量 verify），
    在 `share` 提交后回传不可变 SHA + 文件清单 + 命令 + 1 行摘要交 `integrator`（可先跑 `kratos_ctl.py preflight --wave red`）。缺骨架或阻塞连卡 2 轮即停报 `BLOCKED`。
