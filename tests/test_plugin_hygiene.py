#!/usr/bin/env python3
"""Structural hygiene tests for the Kratos plugin manifest, skills, and root dev rules."""

from __future__ import annotations

import json
from pathlib import Path
import re
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent


def parse_frontmatter(text: str) -> dict[str, str]:
    match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", text, re.DOTALL)
    if not match:
        return {}
    fields: dict[str, str] = {}
    current_key: str | None = None
    buf: list[str] = []

    def flush() -> None:
        if current_key is not None:
            fields[current_key] = " ".join(part.strip() for part in buf if part.strip()).strip()

    for line in match.group(1).splitlines():
        if not line.strip():
            continue
        if not line.startswith((" ", "\t")) and ":" in line:
            flush()
            key, val = line.split(":", 1)
            current_key = key.strip()
            val = val.strip()
            buf = [] if val in (">", ">-", "|", "|-") else [val.strip("\"'")]
        elif current_key is not None:
            buf.append(line.strip())
    flush()
    return fields


class KratosPluginHygieneTests(unittest.TestCase):
    def test_plugin_manifest_is_valid_json(self) -> None:
        data = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(data.get("name"), "kratos")

    def test_all_skills_have_valid_frontmatter(self) -> None:
        skill_files = sorted((REPO_ROOT / "skills").glob("*/SKILL.md"))
        self.assertGreaterEqual(len(skill_files), 1)
        for skill_md in skill_files:
            fm = parse_frontmatter(skill_md.read_text(encoding="utf-8"))
            self.assertEqual(fm.get("name"), skill_md.parent.name, str(skill_md))
            self.assertTrue(fm.get("description"), f"missing description in {skill_md}")

    def test_dev_agents_md_stays_at_plugin_root_not_leaked_in_rules(self) -> None:
        root_agents = REPO_ROOT / "AGENTS.md"
        self.assertTrue(root_agents.exists())
        text = root_agents.read_text(encoding="utf-8")
        self.assertIn("/agentic-core", text)
        self.assertIn("/skill-taste", text)
        self.assertFalse(
            (REPO_ROOT / "rules" / "AGENTS.md").exists(),
            "plugin dev AGENTS.md must stay at repo root so it does not leak into business repos",
        )


if __name__ == "__main__":
    unittest.main()
