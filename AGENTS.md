# Kratos Plugin Dev Rules

- 设计或修改本插件任意 `SKILL.md`、Specialist Card、Rule、资产模板或脚本前，先 `read_file` 加载 `/agentic-core`；涉及 `SKILL.md` 时同步 `read_file` 加载 `/skill-taste`。
- 修改 `scripts/`、`hooks/` 或 `tests/` 后，在插件根目录用系统 Python 运行 `python -B -S tests/run_tests.py` 验绿（`scripts/` 与 `hooks/` 守纯 stdlib 且单文件 `<= 800` 行，纯文档改动可用 `--fast` 秒级跑布线与预算检查；若已建隔离 `.venv` 可顺手跑 `ruff check .`，提交前 `.githooks/pre-commit` 会自动清理测试缓存并按改动分层复跑）。
- 本仓属多 Skill 强耦合插件：新建或大幅重构协议、Skill、`hooks/` 或门禁脚本时，先在 `plugins/` 目录外的隔离 worktree（如 `%TEMP%/kratos-wt-*`）或完整临时副本物化完整候选 Diff 并对候选版跑绿单测，再派零背景**红白成对压测**（白：含轻档实演与正向目标核对；红：锚定真实威胁模型——LLM 绕过、假绿灯、越界改树、隐私外泄、不可信仓/输入注入与删旧退化，每条附触发链与代价，未发现即如实回报；不作证纯软提醒拒收恶意构句补丁，排除高危威胁不归作者自裁），修净可复现漏洞、越界与删旧退化并**反向验正常研发流零误杀**后再落盘；局部改错字、换链接跳过。
- **反膨胀演进纪律（`/agentic-eval`）**：在真实业务仓跑满 `>= 3` 条完整 Track 并收集外部摩擦样本前，冻结协议层新 `feat`；仅对未经真实轨验证的试行条款用 HTML 注释标 `<!-- Provisional: ... -->`（不污染指令正文），连续 5 条真实轨零触发即删。
