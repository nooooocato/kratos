#!/usr/bin/env python3
"""Structural hygiene & TDD unit tests for the Kratos plugin wiring analyzer."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from plugin_wiring import (  # noqa: E402
    ALLOWED_SKILL_CYCLES,
    AuditReport,
    analyze_plugin,
    format_wiring_graph,
)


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


def write_tree(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")


def minimal_valid_plugin() -> dict[str, str]:
    """Build a minimal self-consistent synthetic Kratos plugin repo for negative/positive tests."""
    return {
        "plugin.json": json.dumps({"name": "kratos", "version": "0.1.0"}) + "\n",
        "AGENTS.md": "# Dev Rules\n- Load /agentic-core and /skill-taste.\n",
        "rules/kratos_adapter.md": (
            "---\ntrigger: model_decision\ndescription: adapter\n---\n"
            "| `kratos-alpha` | `kratos-beta` |\n"
        ),
        "skills/kratos-alpha/SKILL.md": (
            "---\nname: kratos-alpha\ndescription: Alpha skill. 不用于 kratos-beta。\n---\n"
            "# Alpha\n"
            "Call `kratos-beta`, read `card.md`, follow `PROTOCOL.md`, run `<plugin_dir>/scripts/tool.py`.\n"
            "Emit `[X_TAG]` and local `[L_TAG]`.\n"
            "Scratch path `/tmp/kratos-scratch-<id>` and `%TEMP%\\kratos-tmp-1` are ignored.\n"
        ),
        "skills/kratos-beta/SKILL.md": (
            "---\nname: kratos-beta\ndescription: Beta skill.\n---\n"
            "# Beta\n"
            "Consume `[X_TAG]`.\n"
        ),
        "references/specialists/card.md": "# Card\nReads `[X_TAG]`.\n",
        "scripts/tool.py": "import helper\nprint(helper.VALUE)\n",
        "scripts/helper.py": "VALUE = 1\n",
        "assets/AGENTS.md": "See [PROTOCOL.md](kratos/PROTOCOL.md) and `assets/PROTOCOL.md`.\n",
        "assets/PROTOCOL.md": "# Protocol\nMentions `AGENTS.md` and `.work/recon.md`.\n",
    }


def finding_codes(report: AuditReport) -> set[str]:
    return {f.code for f in report.findings}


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

    def test_real_repo_passes_wiring_and_tag_static_analysis(self) -> None:
        report = analyze_plugin(REPO_ROOT)
        self.assertEqual(report.findings, [], "\n".join(str(f) for f in report.findings))
        self.assertGreaterEqual(len(report.skills), 7)
        self.assertEqual(set(report.cycles), ALLOWED_SKILL_CYCLES)
        graph = format_wiring_graph(report)
        self.assertIn("kratos-review", graph)
        self.assertIn("[CONTRACT_MUTATION]", graph)

    def test_production_python_files_within_line_budget(self) -> None:
        max_lines = 800
        offenders: list[str] = []
        for dir_name in ("scripts", "hooks"):
            base = REPO_ROOT / dir_name
            if not base.is_dir():
                continue
            for py_file in sorted(base.rglob("*.py")):
                if "__pycache__" in py_file.parts:
                    continue
                line_count = len(py_file.read_text(encoding="utf-8").splitlines())
                if line_count > max_lines:
                    rel = py_file.relative_to(REPO_ROOT).as_posix()
                    offenders.append(f"{rel}: {line_count}L > {max_lines}L")
        self.assertEqual(
            offenders,
            [],
            "Production Python files exceed 800-line ceiling (split cleanly into scripts/_kratos/):\n  "
            + "\n  ".join(offenders),
        )


class PluginWiringAnalyzerTddTests(unittest.TestCase):
    """Negative & red-team tests proving every static check actually fails red on broken wiring."""

    SYNTH_CROSS = frozenset({"[X_TAG]"})
    SYNTH_LOCAL = frozenset({"[L_TAG]"})

    def _run(
        self,
        files: dict[str, str],
        *,
        cross: frozenset[str] = SYNTH_CROSS,
        local: frozenset[str] = SYNTH_LOCAL,
        allowed_cycles: frozenset[frozenset[str]] = frozenset(),
    ) -> AuditReport:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tree(root, files)
            return analyze_plugin(
                root,
                cross_file_tags=cross,
                local_tags=local,
                allowed_cycles=allowed_cycles,
            )

    def test_minimal_valid_synthetic_plugin_passes_cleanly(self) -> None:
        report = self._run(minimal_valid_plugin())
        self.assertEqual(report.findings, [], report.findings)
        self.assertEqual(report.skills, ["kratos-alpha", "kratos-beta"])
        self.assertEqual(report.skill_edges["kratos-alpha"]["skills"], ["kratos-beta"])
        self.assertEqual(report.skill_edges["kratos-beta"]["skills"], [])
        self.assertEqual(report.cycles, [])
        self.assertEqual(
            report.tag_locations["[X_TAG]"],
            [
                "references/specialists/card.md",
                "skills/kratos-alpha/SKILL.md",
                "skills/kratos-beta/SKILL.md",
            ],
        )

    def test_catches_missing_adapter_route_and_unknown_multi_hyphen_skill(self) -> None:
        files = minimal_valid_plugin()
        files["rules/kratos_adapter.md"] = "---\ntrigger: model_decision\n---\n`kratos-alpha`\n"
        files["skills/kratos-alpha/SKILL.md"] += "\nDelegate to `kratos-foo-bar`.\n"
        report = self._run(files)
        codes = finding_codes(report)
        self.assertIn("MISSING_ADAPTER_ROUTE", codes)
        self.assertIn("UNKNOWN_SKILL_REF", codes)
        self.assertTrue(any("kratos-foo-bar" in f.detail for f in report.findings))

    def test_catches_broken_plugin_dir_path(self) -> None:
        files = minimal_valid_plugin()
        files["skills/kratos-beta/SKILL.md"] += "\nRun `<plugin_dir>/scripts/ghost.py`.\n"
        report = self._run(files)
        self.assertIn("BROKEN_PLUGIN_PATH", finding_codes(report))

    def test_runtime_dot_work_path_cannot_mask_orphan_specialist_card(self) -> None:
        # Red-team case: PROTOCOL.md mentions `.work/recon.md`, which must NOT count as wiring
        # `references/specialists/recon.md`!
        files = minimal_valid_plugin()
        files["references/specialists/recon.md"] = "# Recon Card\n"
        report = self._run(files)
        self.assertIn("ORPHAN_REF", finding_codes(report))
        self.assertTrue(
            any("references/specialists/recon.md" in f.path for f in report.findings)
        )

    def test_catches_orphan_script_and_orphan_asset_template(self) -> None:
        files = minimal_valid_plugin()
        files["scripts/unused_tool.py"] = "print('orphan')\n"
        files["assets/orphan_doc.md"] = "# Unused\n"
        report = self._run(files)
        codes = finding_codes(report)
        self.assertIn("ORPHAN_SCRIPT", codes)
        self.assertIn("ORPHAN_ASSET", codes)

    def test_frontmatter_exclusions_do_not_create_fake_cycles_while_body_cycles_caught(self) -> None:
        # In minimal_valid_plugin(), kratos-alpha frontmatter says "不用于 kratos-beta" and body
        # calls kratos-beta; beta does NOT call alpha -> 0 cycles.
        # Now add a body transition beta -> alpha without allowlisting it -> UNEXPECTED_CYCLE.
        files = minimal_valid_plugin()
        files["skills/kratos-beta/SKILL.md"] += "\nLoop back to `kratos-alpha`.\n"
        report = self._run(files)
        self.assertIn("UNEXPECTED_CYCLE", finding_codes(report))

        # Passing a stale allowed_cycles entry that does not exist must be flagged.
        clean_report = self._run(
            minimal_valid_plugin(),
            allowed_cycles=frozenset({frozenset({"kratos-alpha", "kratos-beta"})}),
        )
        self.assertIn("STALE_ALLOWED_CYCLE", finding_codes(clean_report))

    def test_catches_bare_and_backticked_unregistered_tags_while_ignoring_fences_and_links(self) -> None:
        files = minimal_valid_plugin()
        files["skills/kratos-beta/SKILL.md"] += (
            "\n```markdown\n[FENCED_FAKE_TAG]\n```\n"
            "Link [not_a_tag](https://example.com) and Rust `#[cfg(test)]`.\n"
            "Bare drifted tag [X_TAG: 随便写] without backticks!\n"
        )
        report = self._run(files)
        unreg = [f for f in report.findings if f.code == "UNREGISTERED_TAG"]
        self.assertEqual(len(unreg), 1, unreg)
        self.assertIn("[X_TAG: 随便写]", unreg[0].detail)

    def test_catches_dangling_cross_file_tag_and_unused_registered_tag(self) -> None:
        files = minimal_valid_plugin()
        # Remove [X_TAG] from beta and card so it only exists in 1 file (dangling!)
        files["skills/kratos-beta/SKILL.md"] = "---\nname: kratos-beta\ndescription: Beta.\n---\n# Beta\n"
        files["references/specialists/card.md"] = "# Card\n"
        report = self._run(
            files,
            cross=frozenset({"[X_TAG]", "[NEVER_USED_CROSS]"}),
            local=frozenset({"[L_TAG]", "[NEVER_USED_LOCAL]"}),
        )
        codes = finding_codes(report)
        self.assertIn("DANGLING_CROSS_FILE_TAG", codes)
        self.assertIn("UNUSED_REGISTERED_TAG", codes)

    def test_redteam_mutual_orphan_ref_ring_and_contagion_to_script(self) -> None:
        files = minimal_valid_plugin()
        files["references/orphan_a.md"] = "See `orphan_b.md`.\n"
        files["references/orphan_b.md"] = "See `orphan_a.md` and run `scripts/dead.py`.\n"
        files["scripts/dead.py"] = "print(1)\n"
        report = self._run(files)
        codes = finding_codes(report)
        self.assertIn("ORPHAN_REF", codes)
        self.assertIn("ORPHAN_SCRIPT", codes)
        orphan_paths = {f.path for f in report.findings if f.code in {"ORPHAN_REF", "ORPHAN_SCRIPT"}}
        self.assertEqual(
            orphan_paths,
            {"references/orphan_a.md", "references/orphan_b.md", "scripts/dead.py"},
        )

    def test_redteam_missing_adapter_and_asset_isolation_substring_and_subdirs(self) -> None:
        # 1. Missing rules/kratos_adapter.md must fail loudly.
        files = minimal_valid_plugin()
        del files["rules/kratos_adapter.md"]
        report = self._run(files)
        self.assertIn("MISSING_ADAPTER", finding_codes(report))

        # 2. Asset self-ref/mutual island detached from skills, substring collision (.work/recon.md),
        #    and subdirectory orphans in assets/ and scripts/.
        files2 = minimal_valid_plugin()
        files2["skills/kratos-alpha/SKILL.md"] = files2["skills/kratos-alpha/SKILL.md"].replace(
            "follow `PROTOCOL.md`, ", ""
        )
        files2["assets/recon.md"] = "# Fake recon asset\n"
        files2["assets/sub/orphan.md"] = "# Subdir orphan\n"
        files2["scripts/sub/orphan.py"] = "print('sub')\n"
        report2 = self._run(files2)
        orphan_assets = {f.path for f in report2.findings if f.code == "ORPHAN_ASSET"}
        self.assertTrue(
            {"assets/PROTOCOL.md", "assets/AGENTS.md", "assets/recon.md", "assets/sub/orphan.md"}
            <= orphan_assets,
            report2.findings,
        )
        self.assertIn("ORPHAN_SCRIPT", finding_codes(report2))

    def test_redteam_inline_triple_backtick_unclosed_fence_and_html_comments(self) -> None:
        # Inline ```code``` on line start must NOT swallow rest of file.
        files = minimal_valid_plugin()
        files["skills/kratos-beta/SKILL.md"] += "\n```[X_TAG]``` note.\n[DRIFT_AFTER_INLINE]\n"
        report = self._run(files)
        self.assertIn("UNREGISTERED_TAG", finding_codes(report))

        # Unclosed code fence must report UNCLOSED_CODE_FENCE.
        files_unclosed = minimal_valid_plugin()
        files_unclosed["skills/kratos-beta/SKILL.md"] += "\n```markdown\nnever closed\n"
        self.assertIn("UNCLOSED_CODE_FENCE", finding_codes(self._run(files_unclosed)))

        # HTML-commented references/tags must NOT keep orphans or cross-file tags alive.
        files_comment = minimal_valid_plugin()
        files_comment["skills/kratos-beta/SKILL.md"] = (
            "---\nname: kratos-beta\ndescription: Beta.\n---\n# Beta\n"
            "<!-- deprecated: [X_TAG], scripts/dead.py -->\n"
        )
        files_comment["references/specialists/card.md"] = "# Card\n"
        files_comment["scripts/dead.py"] = "print('dead')\n"
        report_c = self._run(files_comment)
        self.assertIn("DANGLING_CROSS_FILE_TAG", finding_codes(report_c))
        self.assertIn("ORPHAN_SCRIPT", finding_codes(report_c))

    def test_redteam_slash_skill_case_underscore_cjk_and_3node_cycle(self) -> None:
        files = minimal_valid_plugin()
        files["rules/kratos_adapter.md"] = (
            "---\ntrigger: model_decision\n---\n`kratos-alpha` `kratos-beta` `kratos-gamma`\n"
        )
        files["skills/kratos-gamma/SKILL.md"] = (
            "---\nname: kratos-gamma\ndescription: Gamma.\n---\n"
            "转交kratos-alpha处理，并测试 /kratos-ghost、kratos-Alpha、kratos-foo_bar。\n"
        )
        files["skills/kratos-beta/SKILL.md"] += "\nGo to /kratos-gamma.\n"
        report = self._run(files)
        codes = finding_codes(report)
        self.assertIn("UNEXPECTED_CYCLE", codes)
        unknowns = {f.detail for f in report.findings if f.code == "UNKNOWN_SKILL_REF"}
        for expected in ("kratos-ghost", "kratos-Alpha", "kratos-foo_bar"):
            self.assertTrue(any(expected in d for d in unknowns), f"missed {expected} in {unknowns}")

    def test_redteam_plugin_dir_traversal_empty_and_bare_dir(self) -> None:
        files = minimal_valid_plugin()
        files["skills/kratos-beta/SKILL.md"] += (
            "\nBad paths: `<plugin_dir>/..`, `<plugin_dir>/...`, `<plugin_dir>/scripts`.\n"
        )
        report = self._run(files)
        broken = [f for f in report.findings if f.code == "BROKEN_PLUGIN_PATH"]
        self.assertEqual(len(broken), 3, broken)

    def test_redteam_tag_edge_cases_script_comments_relative_import_and_graph_scope(self) -> None:
        files = minimal_valid_plugin()
        files["scripts/tool.py"] = "from . import helper\n# old comment [X_TAG]\nprint(helper.VALUE)\n"
        files["skills/kratos-beta/SKILL.md"] = (
            "---\nname: kratos-beta\ndescription: Beta.\n---\n"
            "Bad [SPACE_LINK](see section 2), nested [OUTER [x]], bad param [red_lock:], [red_lock: garbage].\n"
        )
        files["references/specialists/card.md"] = "# Card\n"
        report = self._run(files)
        # Relative import `from . import helper` must NOT false-positive as ORPHAN_SCRIPT.
        self.assertNotIn("ORPHAN_SCRIPT", finding_codes(report))
        # Comment `# old comment [X_TAG]` in tool.py must NOT keep [X_TAG] alive!
        self.assertIn("DANGLING_CROSS_FILE_TAG", finding_codes(report))
        unreg = [f.detail for f in report.findings if f.code == "UNREGISTERED_TAG"]
        for bad in ("[SPACE_LINK]", "[OUTER [x]]", "[red_lock:]", "[red_lock: garbage]"):
            self.assertTrue(any(bad in d for d in unreg), f"missed {bad} in {unreg}")

        # format_wiring_graph must respect custom cross_file_tags (not hardcode global CROSS_FILE_TAGS).
        valid_report = self._run(minimal_valid_plugin())
        graph = format_wiring_graph(valid_report)
        self.assertIn("[cross] [X_TAG]", graph)
        self.assertIn("[local] [L_TAG]", graph)

    def test_catches_readme_missing_skill_mermaid_drift_hardcoded_model_and_doc_budget(self) -> None:
        files = minimal_valid_plugin()
        files["references/agy-models.md"] = (
            "# Models\n"
            "| 模型 | 档位 |\n"
            "| :--- | :--- |\n"
            "| **Gemini Neon** | High |\n"
            "| **Claude Opus 5.5** | High |\n"
        )
        files["skills/kratos-alpha/SKILL.md"] += (
            "\nSee `agy-models.md`; avoid Claude unless approved; leaked Neon here.\n"
        )
        files["README.md"] = (
            "# Demo\n"
            "| `/kratos-alpha` |\n"
            "```mermaid\n"
            "flowchart TD\n"
            '  A["/kratos-alpha] --> B["ok"]\n'
            "```\n"
        )
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tree(root, files)
            report = analyze_plugin(
                root,
                cross_file_tags=self.SYNTH_CROSS,
                local_tags=self.SYNTH_LOCAL,
                max_reachable_chars=100,
            )
        codes = finding_codes(report)
        self.assertIn("HARDCODED_MODEL_NAME", codes)
        self.assertIn("MISSING_README_SKILL", codes)
        self.assertIn("MISSING_README_MERMAID_SKILL", codes)
        self.assertIn("BROKEN_MERMAID_SYNTAX", codes)
        self.assertIn("DOC_BUDGET_EXCEEDED", codes)
        # Broad family name "Claude" must NOT trigger HARDCODED_MODEL_NAME; only "Neon" does.
        model_findings = [f for f in report.findings if f.code == "HARDCODED_MODEL_NAME"]
        self.assertEqual(len(model_findings), 1)
        self.assertIn("neon", model_findings[0].detail)
        self.assertNotIn("claude", model_findings[0].detail)

    def test_redteam_wiring_catches_readme_ghost_commented_mermaid_fenced_model_and_frontmatter_bloat(self) -> None:
        files = minimal_valid_plugin()
        files["references/agy-models.md"] = (
            "# Models\n"
            "| 模型 | 档位 |\n"
            "| :--- | :--- |\n"
            "| **Gemini Neon** | High |\n"
            "| **Claude Opus 5.5** | High |\n"
            "| **Orchestrator (Neon/Carbon)** | Fixed |\n"
        )
        # Generic word "Orchestrator" must NOT false-positive, while fenced lowercase "gemini-neon" & "Opus" MUST fail
        files["skills/kratos-alpha/SKILL.md"] = (
            "---\nname: kratos-alpha\ndescription: " + ("x" * 180) + "\n---\n"
            "# Alpha\n"
            "The Wave Orchestrator calls `kratos-beta`, reads `card.md`, `agy-models.md`, `PROTOCOL.md`, `<plugin_dir>/scripts/tool.py`.\n"
            "Emit `[X_TAG]` and `[L_TAG]`.\n"
            "```text\nmodel: gemini-neon and Claude Opus\n```\n"
        )
        files["README.md"] = (
            "# Demo\n"
            "Uses `/kratos-alpha`, `/kratos-beta`, and `/kratos-ghost`.\n"
            "<!--\n```mermaid\nflowchart TD\n  A[\"/kratos-alpha\"] --- B[\"/kratos-beta\"]\n```\n-->\n"
            "```mermaid\n"
            "flowchart TD\n"
            "  %% /kratos-beta\n"
            '  A["/kratos-alpha"] --> B["done"]\n'
            "```\n"
        )
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_tree(root, files)
            report = analyze_plugin(
                root,
                cross_file_tags=self.SYNTH_CROSS,
                local_tags=self.SYNTH_LOCAL,
                max_reachable_chars=250,
            )
        codes = finding_codes(report)
        self.assertIn("HARDCODED_MODEL_NAME", codes)
        self.assertIn("UNKNOWN_SKILL_REF", codes)
        self.assertIn("MISSING_README_MERMAID_SKILL", codes)
        self.assertIn("DOC_BUDGET_EXCEEDED", codes)
        mf = [f for f in report.findings if f.code == "HARDCODED_MODEL_NAME"][0]
        self.assertIn("neon", mf.detail)
        self.assertIn("opus", mf.detail)
        self.assertNotIn("orchestrator", mf.detail)

    def test_redteam_frontmatter_model_leak_and_tilde_mermaid_fence_caught(self) -> None:
        files = minimal_valid_plugin()
        files["references/agy-models.md"] = (
            "# Models\n"
            "| 模型 | 档位 |\n"
            "| :--- | :--- |\n"
            "| **Gemini Neon** | High |\n"
            "| **Claude Opus 5.5** | High |\n"
        )
        files["skills/kratos-alpha/SKILL.md"] = (
            "---\nname: kratos-alpha\ndescription: Always invoke Gemini Neon and Opus 5.5 here.\n---\n"
            "# Alpha\n"
            "Call `kratos-beta`, read `card.md`, `agy-models.md`, `PROTOCOL.md`, `<plugin_dir>/scripts/tool.py`.\n"
            "Emit `[X_TAG]` and `[L_TAG]`.\n"
        )
        files["README.md"] = (
            "# Demo\n"
            "Uses `/kratos-alpha` and `/kratos-beta`.\n"
            "~~~mermaid\n"
            "flowchart TD\n"
            '  A["/kratos-alpha] --> B["done"]\n'
            "~~~\n"
        )
        report = self._run(files)
        codes = finding_codes(report)
        self.assertIn("HARDCODED_MODEL_NAME", codes)
        self.assertIn("BROKEN_MERMAID_SYNTAX", codes)
        self.assertIn("MISSING_README_MERMAID_SKILL", codes)
        mf = [f for f in report.findings if f.code == "HARDCODED_MODEL_NAME"][0]
        self.assertIn("neon", mf.detail)
        self.assertIn("opus", mf.detail)

    def test_catches_broken_orphan_and_python3_first_hook_configs(self) -> None:
        files = minimal_valid_plugin()
        files["hooks/live.py"] = "import sys; sys.stdout.write('{}\\n')\n"
        files["hooks/dead.py"] = "print('orphan')\n"
        files["hooks/dead.sh"] = "echo orphan\n"
        files["hooks.json"] = json.dumps({
            "bad-hook": {
                "enabled": "false",
                "PreToolUes": [],
                "PreInvocation": [
                    {
                        "type": "command",
                        "command": "python3 -B -S ./hooks/live.py || python -B -S hooks\\missing.py",
                    },
                    {
                        "type": "command",
                        "command": 'python "$PLUGIN_ROOT/hooks/ghost.py" && python hooks/../scripts/tool.py',
                    },
                    {"type": "http", "command": "http://example.com"},
                ],
                "PreToolUse": [
                    {
                        "matcher": 123,
                        "hooks": [
                            {"type": "command", "command": "python3 -B -S hooks/live.py"},
                        ],
                    }
                ],
            }
        })
        report = self._run(files)
        codes = finding_codes(report)
        self.assertIn("INVALID_HOOKS_JSON", codes)
        self.assertIn("HOOK_PYTHON3_BEFORE_PYTHON", codes)
        broken = [f for f in report.findings if f.code == "BROKEN_HOOK_SCRIPT"]
        self.assertEqual(len(broken), 3, broken)
        orphans = {f.path for f in report.findings if f.code == "ORPHAN_HOOK_SCRIPT"}
        self.assertEqual(orphans, {"hooks/dead.py", "hooks/dead.sh"})

        # Non-canonical repo_root (macOS /var->/private/var, Windows 8.3 short paths, or '..' segments)
        valid_files = minimal_valid_plugin()
        valid_files["hooks/live.py"] = "import sys; sys.stdout.write('{}\\n')\n"
        valid_files["hooks.json"] = json.dumps({
            "ok-hook": {
                "enabled": True,
                "PreInvocation": [{"type": "command", "command": "python -B -S hooks/live.py"}],
            }
        })
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            write_tree(ws, valid_files)
            non_canonical_root = ws / ".." / "ws"
            nc_report = analyze_plugin(
                non_canonical_root,
                cross_file_tags=self.SYNTH_CROSS,
                local_tags=self.SYNTH_LOCAL,
                allowed_cycles=frozenset(),
            )
            self.assertEqual(nc_report.findings, [], nc_report.findings)

    def test_catches_empty_model_table_silently_disabling_ssot_guard(self) -> None:
        files = minimal_valid_plugin()
        # Even with a second bold table below, primary table losing bold codenames MUST report EMPTY_MODEL_TABLE
        files["references/agy-models.md"] = (
            "# Models\n"
            "| `Gemini Neon` | High |\n\n"
            "## Other Table\n"
            "| **Architect** | default |\n"
        )
        files["skills/kratos-alpha/SKILL.md"] += "\nSee `agy-models.md`.\n"
        report = self._run(files)
        self.assertIn("EMPTY_MODEL_TABLE", finding_codes(report))

    def test_redteam_subpackage_ast_reachability_illegal_relative_and_prose_bypass(self) -> None:
        # 1. Valid subpackage imports (`from _kratos.proc import run` -> `from .common import X` -> `import helper`)
        files = minimal_valid_plugin()
        files["scripts/tool.py"] = "import json\nfrom _kratos.proc import run\nprint(run())\n"
        files["scripts/_kratos/__init__.py"] = '"""private internals"""\n'
        files["scripts/_kratos/common.py"] = "VALUE = 42\n"
        files["scripts/_kratos/proc.py"] = (
            "from .common import VALUE\n"
            "from helper import VALUE as HVAL\n"
            "def run(): return VALUE + HVAL\n"
        )
        # Dead siblings (including stdlib-name collision `json.py`) + prose-mentioned private file must be ORPHAN_SCRIPT
        files["scripts/_kratos/dead.py"] = "DEAD = 1\n"
        files["scripts/_kratos/json.py"] = "SHADOW = 1\n"
        files["skills/kratos-alpha/SKILL.md"] += "\nInternal note mentioning `_kratos/dead.py`.\n"
        report = self._run(files)
        orphans = {f.path for f in report.findings if f.code == "ORPHAN_SCRIPT"}
        self.assertEqual(orphans, {"scripts/_kratos/dead.py", "scripts/_kratos/json.py"}, report.findings)
        self.assertNotIn("INVALID_RELATIVE_IMPORT", finding_codes(report))

        # 2. `from _kratos import helper` must NOT falsely resurrect top-level `scripts/helper.py`
        files_iso = minimal_valid_plugin()
        files_iso["scripts/tool.py"] = "from _kratos import helper\nprint(helper.V)\n"
        files_iso["scripts/_kratos/__init__.py"] = ""
        files_iso["scripts/_kratos/helper.py"] = "V = 1\n"
        report_iso = self._run(files_iso)
        orphans_iso = {f.path for f in report_iso.findings if f.code == "ORPHAN_SCRIPT"}
        self.assertEqual(orphans_iso, {"scripts/helper.py"}, report_iso.findings)

        # 3. Runtime-illegal `from ..helper import VALUE` inside `scripts/_kratos/proc.py` MUST fail loudly!
        files_bad_rel = minimal_valid_plugin()
        files_bad_rel["scripts/tool.py"] = "from _kratos.proc import run\nprint(run())\n"
        files_bad_rel["scripts/_kratos/__init__.py"] = ""
        files_bad_rel["scripts/_kratos/proc.py"] = "from ..helper import VALUE\ndef run(): return VALUE\n"
        report_bad = self._run(files_bad_rel)
        codes_bad = finding_codes(report_bad)
        self.assertIn("INVALID_RELATIVE_IMPORT", codes_bad, report_bad.findings)
        self.assertIn("ORPHAN_SCRIPT", codes_bad, report_bad.findings)

    def test_catches_provisional_cap_exceeded_and_visible_provisional_heading(self) -> None:
        files = minimal_valid_plugin()
        files["skills/kratos-alpha/SKILL.md"] += (
            "\n<!-- Provisional: p1 -->\n<!-- Provisional: p2 -->\n"
        )
        files["skills/kratos-beta/SKILL.md"] += (
            "\n<!-- Provisional: p3 -->\n<!-- Provisional: p4 -->\n"
        )
        files["references/specialists/card.md"] = (
            "# Card *(Provisional)*\nReads `[X_TAG]` and mentions Provisional in prose.\n"
        )
        report = self._run(files)
        codes = finding_codes(report)
        self.assertIn("PROVISIONAL_CAP_EXCEEDED", codes, report.findings)
        self.assertIn("VISIBLE_PROVISIONAL_HEADING", codes, report.findings)
        self.assertEqual(len(report.provisional_clauses), 4)

        # Within cap (<=3 HTML comments) & backticked syntax examples MUST NOT burn Provisional slots
        ok_files = minimal_valid_plugin()
        ok_files["skills/kratos-alpha/SKILL.md"] += (
            "\n<!-- Provisional: p1 -->\n<!-- Provisional: p2 -->\n<!-- Provisional: p3 -->\n"
            "Wrap trial clauses in `<!-- Provisional: reason -->` or ``<!-- Provisional: `slot` -->`` comments.\n"
        )
        ok_files["references/specialists/card.md"] += "\nUnmeasured estimates labeled `Provisional`.\n"
        ok_report = self._run(ok_files)
        self.assertEqual(ok_report.findings, [], ok_report.findings)
        self.assertEqual(len(ok_report.provisional_clauses), 3)
        self.assertIn("[Provisional Clauses] 3 / 3", format_wiring_graph(ok_report))

        # CJK fullwidth parens, inner emphasis, and prefix/suffix-qualified headings MUST be caught
        for bad_heading in (
            "# Card（Provisional）",
            "## Subheading (Provisional: pending 3 tracks)",
            "# Feature (*Provisional*)",
            "## Heading (_Provisional_)",
            "# 过夜停泊（试行Provisional）",
            "# Feature [Draft / Provisional]",
        ):
            bad_h = minimal_valid_plugin()
            bad_h["references/specialists/card.md"] = f"{bad_heading}\nReads `[X_TAG]`.\n"
            rep_h = self._run(bad_h)
            self.assertIn("VISIBLE_PROVISIONAL_HEADING", finding_codes(rep_h), rep_h.findings)


if __name__ == "__main__":
    if "--graph" in sys.argv:
        sys.argv.remove("--graph")
        report = analyze_plugin(REPO_ROOT)
        print(format_wiring_graph(report))
        if report.findings:
            print("\n=== FINDINGS ===")
            for f in report.findings:
                print(f"  [{f.code}] {f.path}: {f.detail}")
            sys.exit(1)
        sys.exit(0)
    unittest.main()
