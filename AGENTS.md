# Kratos Plugin Dev Rules

- 设计或修改本插件任意 `SKILL.md`、Specialist Card、Rule、资产模板或脚本前，先 `read_file` 加载 `/agentic-core`；涉及 `SKILL.md` 时同步 `read_file` 加载 `/skill-taste`。
- 修改 `scripts/` 或 `tests/` 后，在插件根目录运行 `python -B -m unittest discover -s tests` 验绿（提交前 `.githooks/pre-commit` 会自动清理测试缓存并复跑单测）。
- 新建或大幅重构协议/Skill 后，按上述两篇规范派零背景子代理冷测；局部改错字、换链接跳过冷测。
