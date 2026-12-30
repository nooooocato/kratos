# <PROJECT_NAME> Agent Rules

> 本仓库由 `kratos/` 微内核驱动——未装插件时直接按 [kratos/PROTOCOL.md](kratos/PROTOCOL.md) 执行。

## 1. 环境与本机隔离
- **跨 OS 适配**：POSIX 用 `./` 与 `VAR=val <cmd>`；Windows PowerShell 用 `.\` 与 `$env:VAR="val"; <cmd>`。
- **工具链**：`<PRIMARY_TOOLCHAIN>`。本机路径、硬件与线程配置放 `.gitignore` 的 `AGENTS.local.md`（`.work/` 同入 `.gitignore`），不写入共享文档。

## 2. 渐进加载入口（规则见 `PROTOCOL.md §1`）
- **L0**：[PROTOCOL.md](kratos/PROTOCOL.md) → [tracks.md](kratos/tracks.md) + [ACTIVE.md](kratos/decisions/ACTIVE.md) + [knowledge/index.md](kratos/knowledge/index.md)
- **L1**：[BACKLOG.md](kratos/BACKLOG.md)（待办按需）、[product.md](kratos/product.md)（现状与品味）、[tech-stack.md](kratos/tech-stack.md)（边界与状态）、
  [product-ambitions.md](kratos/product-ambitions.md)（仅决策参照，不抢跑）；交互项目按需另查 `kratos/journeys.md`（业务旅程与体验裁决）
- **可选专有 SOP 挂载槽**：纯文档放 `kratos/guides/<topic>.md` 并在此挂「链接 + 触发时机」；带脚本工具闭环放 `.agents/skills/`。

## 3. 工程底线
<MODULE_BOUNDARY_OR_CORE_INVARIANTS>
- **Zero Bonsai**：新抽象在同一 Track 端到端接通并清理被替代旧路径，不留 `0`-caller 空壳。
- **动态指标 SSOT**：易变数值门槛只留在活跃 Track 的 `spec.md` 与校验脚本中，不跨文档复读。
