#!/usr/bin/env python3
"""Unit tests for Kratos drift_radar.py backlog capacity & count-drift checks."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "drift_radar.py"


def init_repo(repo: Path) -> None:
    for args in [
        ("init",),
        ("config", "user.email", "test@kratos.local"),
        ("config", "user.name", "Kratos Test"),
    ]:
        subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)


def commit_file(repo: Path, rel: str, content: str, msg: str = "update") -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], capture_output=True, check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", msg], capture_output=True, check=True)


def run_radar(repo: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(repo), *extra],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def make_backlog(header_n: int, cap: int, actual_rows: int, *, include_sample_comment: bool = False) -> str:
    lines = [
        f"# Actionable Backlog (`{header_n} / {cap}`)",
        "",
        "| 优先级 | 待办事项（1 行说清现象/目标） | 来源 / 锚点 |",
        "| :--- | :--- | :--- |",
    ]
    if include_sample_comment:
        lines.extend(
            [
                "<!-- 样例（登记真实条目后可删）：",
                "| P1 | 示例事项不应被计入 | src/example.ts:1 |",
                "-->",
            ]
        )
    for i in range(1, actual_rows + 1):
        lines.append(f"| P1 | 待办项 {i} | src/mod_{i}.rs:{i} |")
    return "\n".join(lines) + "\n"


class DriftRadarBacklogTests(unittest.TestCase):
    def test_repo_without_backlog_omits_backlog_section(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_file(repo, "README.md", "hi\n", "init")
            proc = run_radar(repo, "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertIsNone(data["backlog"])

    def test_empty_backlog_ignores_html_comment_sample_row(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_file(
                repo,
                "kratos/BACKLOG.md",
                make_backlog(0, 30, 0, include_sample_comment=True),
                "init backlog",
            )
            proc = run_radar(repo, "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            bl = json.loads(proc.stdout)["backlog"]
            self.assertEqual(bl["actual_count"], 0)
            self.assertEqual(bl["header_count"], 0)
            self.assertEqual(bl["cap"], 30)
            self.assertEqual(bl["status"], "OK")
            self.assertFalse(bl["count_drift"])

    def test_near_cap_and_at_cap_and_custom_cap_emit_human_notice(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            # Custom cap=10, 8 rows = 80% -> NEAR_CAP
            commit_file(repo, "kratos/BACKLOG.md", make_backlog(8, 10, 8), "8/10")
            j1 = run_radar(repo, "--json")
            self.assertEqual(j1.returncode, 0, j1.stderr)
            bl1 = json.loads(j1.stdout)["backlog"]
            self.assertEqual(bl1["status"], "NEAR_CAP")
            self.assertEqual(bl1["cap"], 10)
            self.assertEqual(bl1["near_threshold"], 8)
            t1 = run_radar(repo)
            self.assertEqual(t1.returncode, 0, t1.stderr)
            self.assertIn("NEAR_CAP", t1.stdout)
            self.assertIn("notify human", t1.stdout)

            # Hit cap 10/10 -> AT_CAP
            commit_file(repo, "kratos/BACKLOG.md", make_backlog(10, 10, 10), "10/10")
            t2 = run_radar(repo)
            self.assertEqual(t2.returncode, 0, t2.stderr)
            self.assertIn("AT_CAP", t2.stdout)
            self.assertIn("notify human", t2.stdout)

    def test_count_drift_detected_when_header_lags_actual_rows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_file(repo, "kratos/BACKLOG.md", make_backlog(2, 30, 5), "drifted count")
            jproc = run_radar(repo, "--json")
            self.assertEqual(jproc.returncode, 0, jproc.stderr)
            bl = json.loads(jproc.stdout)["backlog"]
            self.assertTrue(bl["count_drift"])
            self.assertEqual(bl["header_count"], 2)
            self.assertEqual(bl["actual_count"], 5)
            tproc = run_radar(repo)
            self.assertIn("COUNT_DRIFT", tproc.stdout)

    def test_kept_sample_comment_and_mid_table_comment_do_not_blind_rows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            content = (
                "# Actionable Backlog (`4 / 30`)\n\n"
                "| 优先级 | 待办事项 | 来源 / 锚点 |\n"
                "| :--- | :--- | :--- |\n"
                "<!-- 样例（登记首条真实事项时替换删除此注释）：\n"
                "| P1 | 示例不应被计入 | example.ts:1 |\n"
                "-->\n"
                "| P0 | 真实项 1 | a.rs:1 |\n"
                "| P1 | 真实项 2 | b.rs:2 |\n"
                "<!-- P2 section -->\n"
                "| P2 | 真实项 3 | c.rs:3 |\n"
                "| P2 | 真实项 4 | d.rs:4 |\n"
            )
            commit_file(repo, "kratos/BACKLOG.md", content, "comments around rows")
            proc = run_radar(repo, "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            bl = json.loads(proc.stdout)["backlog"]
            self.assertEqual(bl["actual_count"], 4)
            self.assertFalse(bl["count_drift"])

    def test_subdir_repo_resolves_toplevel_backlog_knowledge_and_rejections(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_file(repo, "kratos/BACKLOG.md", make_backlog(25, 30, 25), "near cap")
            commit_file(
                repo,
                "kratos/decisions/archive/REJECTED-foo.md",
                "# REJECTED: foo\nNo.\n",
                "add rejection",
            )
            sub = repo / "packages" / "web"
            sub.mkdir(parents=True, exist_ok=True)
            commit_file(repo, "packages/web/index.ts", "export const x = 1;\n", "add web")
            proc = run_radar(sub, "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertIsNotNone(data["backlog"])
            self.assertEqual(data["backlog"]["status"], "NEAR_CAP")
            self.assertEqual(data["backlog"]["actual_count"], 25)
            self.assertEqual(len(data["rejected_decisions"]), 1)

    def test_inline_comment_tokens_tilde_fences_and_four_backtick_fences(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            content = (
                "# Actionable Backlog (`4 / 30`)\n\n"
                "```html\n<!-- unclosed comment inside code fence\n```\n\n"
                "~~~markdown\n| P1 | Fake tilde row | x:1 |\n~~~\n\n"
                "````markdown\n```md\n| P1 | Fake nested fence row | y:2 |\n```\n````\n\n"
                "| 优先级 | 待办事项 | 来源 / 锚点 |\n"
                "| - | - | - |\n"
                "| P1 | 解析 `<!--` 注释边界 | a.py:1 |\n"
                "| P1 | 中间项不能被吞 | b.py:2 |\n"
                "| P1 | 中间项2 | c.py:3 |\n"
                "| P1 | 闭合 `-->` 注释边界 | d.py:4 |\n"
                "<!-- footer comment -->\n"
            )
            commit_file(repo, "kratos/BACKLOG.md", content, "fences + inline comment + single dash")
            proc = run_radar(repo, "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            bl = json.loads(proc.stdout)["backlog"]
            self.assertEqual(bl["actual_count"], 4)
            self.assertFalse(bl["count_drift"])

    def test_bom_fullwidth_parens_frontmatter_and_multi_ratio_heading(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            # Case A: UTF-8 BOM + YAML frontmatter + full-width parens + custom cap 10
            bom_content = (
                "\ufeff---\n"
                "owner: team\n"
                "kind: ledger\n"
                "updated: 2026-12-20\n"
                "notes: test\n"
                "---\n\n"
                "# Actionable Backlog（8 / 10）\n\n"
                "| 优先级 | 待办事项 | 来源 |\n"
                "| :--- | :--- | :--- |\n"
                + "".join(f"| P1 | 项 {i} | f:{i} |\n" for i in range(1, 9))
            )
            commit_file(repo, "kratos/BACKLOG.md", bom_content, "bom + frontmatter + fullwidth")
            p1 = run_radar(repo, "--json")
            self.assertEqual(p1.returncode, 0, p1.stderr)
            b1 = json.loads(p1.stdout)["backlog"]
            self.assertEqual(b1["header_count"], 8)
            self.assertEqual(b1["cap"], 10)
            self.assertEqual(b1["status"], "NEAR_CAP")
            self.assertFalse(b1["count_drift"])

            # Case B: Multi-ratio title picks trailing ratio (5 / 30), not (1/2)
            multi = (
                "# Actionable Backlog (1/2) (`5 / 30`)\n\n"
                "| 优先级 | 待办事项 | 来源 |\n"
                "| :--- | :--- | :--- |\n"
                + "".join(f"| P1 | 项 {i} | f:{i} |\n" for i in range(1, 6))
            )
            commit_file(repo, "kratos/BACKLOG.md", multi, "multi ratio")
            p2 = run_radar(repo, "--json")
            self.assertEqual(p2.returncode, 0, p2.stderr)
            b2 = json.loads(p2.stdout)["backlog"]
            self.assertEqual(b2["header_count"], 5)
            self.assertEqual(b2["cap"], 30)
            self.assertEqual(b2["status"], "OK")
            self.assertFalse(b2["count_drift"])

    def test_commit_marker_injection_non_ascii_ledger_and_hr_backlog(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            # Non-ASCII track spec edited 3x in 48h, including commit subject containing ===COMMIT===
            spec = "kratos/tracks/登录_20261220/spec.md"
            commit_file(repo, spec, "v1\n", "init ===COMMIT=== spec")
            commit_file(repo, spec, "v2\n", "rev2 ===COMMIT=== spec")
            commit_file(repo, spec, "v3\n", "rev3")
            # Horizontal rules `---` and chained HTML comments in BACKLOG.md must not blind rows
            hr_backlog = (
                "---\n"
                "# Actionable Backlog (`2 / 30`)\n\n"
                "| 优先级 | 待办事项 | 来源 |\n"
                "| :--- | :--- | :--- |\n"
                "<!-- note --> <!--\n"
                "| P1 | commented row | x:1 |\n"
                "-->\n"
                "| P1 | real 1 | a.py:1 |\n"
                "| P1 | real 2 | b.py:2 |\n"
                "---\n"
            )
            commit_file(repo, "kratos/BACKLOG.md", hr_backlog, "add backlog")

            proc = run_radar(repo, "--json")
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertTrue(
                any(o["type"] == "LEDGER_THRASH" and "登录_20261220" in o["detail"] for o in data["outliers"])
            )
            self.assertEqual(data["backlog"]["actual_count"], 2)
            self.assertFalse(data["backlog"]["count_drift"])


if __name__ == "__main__":
    unittest.main()
