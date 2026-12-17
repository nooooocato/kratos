# <PROJECT_NAME> Agent Rules

> 本仓库由 `kratos/` 微内核驱动——即使未安装任何插件，请先读 [kratos/PROTOCOL.md](kratos/PROTOCOL.md)。

## 1. 环境与本机隔离
- **跨 OS 适配**：POSIX 用 `./` 与 `VAR=val <cmd>`；Windows PowerShell 用 `.\` 与 `$env:VAR="val"; <cmd>`（严禁在 Windows 调用 Linux `timeout <sec>`）。
- **工具链**：`<PRIMARY_TOOLCHAIN>`。本机路径、硬件规格与线程数放进 `.gitignore` 的 `AGENTS.local.md`（临时工作区 `.work/` 同入 `.gitignore`），绝不写入共享文档。

## 2. 按需加载入口（严禁全量读取）
- **日常开工（L0）**：[kratos/PROTOCOL.md](kratos/PROTOCOL.md) → [tracks.md](kratos/tracks.md) + [decisions/ACTIVE.md](kratos/decisions/ACTIVE.md) + [knowledge/index.md](kratos/knowledge/index.md)。
- **按需查阅（L1）**：[product.md](kratos/product.md)（现状与品味）、[tech-stack.md](kratos/tech-stack.md)（依赖与模块边界）；[product-ambitions.md](kratos/product-ambitions.md) **仅在架构决策时参照，日常禁抢跑**。
- **可选专有 SOP 挂载槽（L1 按需加载，无则留空）**：纯文档规范放 `kratos/guides/<topic>.md` 并在此挂一行「链接 + 触发时机」；带脚本/需宿主自动发现的工具闭环放 `.agents/skills/`。
- **冷区隔离（L2）**：日常开发禁读 `kratos/archive/` 与 `kratos/decisions/archive/`。

## 3. 硬边界与工程底线
<MODULE_BOUNDARY_OR_CORE_INVARIANTS>
- **Zero Bonsai**：新抽象必须在同一 Track 端到端接通并清理被替代的旧路径，禁止留 `0`-caller 空架子。
- **动态指标单一来源（SSOT）**：易变数值门槛只留在活跃 Track 的 `spec.md` 与校验脚本中，不跨文档复制。
- **有状态大控制器预警**：不按行数瞎拆纯表/编解码器；但向 `>=1,000` 行可变/加锁/管生命周期的控制器加新分支前，先抽纯无状态求解器或显式状态对象。
