#!/usr/bin/env python3
"""Unit tests for Kratos drift_radar.py backlog capacity & count-drift checks."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "drift_radar.py"


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def init_repo(repo: Path) -> None:
    env = _clean_env()
    for args in [
        ("init",),
        ("config", "user.email", "test@kratos.local"),
        ("config", "user.name", "Kratos Test"),
    ]:
        subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=env, check=True)


def commit_file(repo: Path, rel: str, content: str, msg: str = "update") -> None:
    env = _clean_env()
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], capture_output=True, env=env, check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", msg], capture_output=True, env=env, check=True)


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

    def test_backlog_cap_only_header_avoids_count_drift_and_enforces_cap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            content = (
                "# Actionable Backlog (`cap: 5`)\n\n"
                "| 优先级 | 待办事项 | 来源 |\n"
                "| :--- | :--- | :--- |\n"
                + "".join(f"| P1 | 项 {i} | a.py:{i} |\n" for i in range(1, 5))
            )
            commit_file(repo, "kratos/BACKLOG.md", content, "cap-only backlog")
            proc = run_radar(repo, "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            bl = json.loads(proc.stdout)["backlog"]
            self.assertEqual(bl["cap"], 5)
            self.assertEqual(bl["actual_count"], 4)
            self.assertIsNone(bl["header_count"])
            self.assertFalse(bl["count_drift"])
            self.assertEqual(bl["status"], "NEAR_CAP")

    def test_batched_stale_knowledge_handles_merges_and_reports_total_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_file(repo, "src/core.py", "v = 1\n", "init src")
            # Create a side branch modifying src/core.py BEFORE cards are committed
            env = _clean_env()
            subprocess.run(["git", "-C", str(repo), "checkout", "-b", "feature"], capture_output=True, env=env, check=True)
            commit_file(repo, "src/core.py", "v = 2\n", "feature edit core")
            subprocess.run(["git", "-C", str(repo), "checkout", "-"], capture_output=True, env=env, check=True)

            # Commit 8 cards anchored to src/core.py (including z_payment_critical.md)
            for name in ["a1", "a2", "a3", "a4", "a5", "b1", "c1", "z_payment_critical"]:
                p = repo / "kratos" / "knowledge" / f"{name}.md"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(f"---\nanchors: [src/core.py]\n---\n# {name}\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "-A"], capture_output=True, env=env, check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "add 8 cards"], capture_output=True, env=env, check=True)

            # Merge feature branch AFTER cards -> merge commit changes src/core.py relative to card SHA
            subprocess.run(
                ["git", "-C", str(repo), "merge", "--no-ff", "feature", "-m", "merge feature"],
                capture_output=True,
                env=env,
                check=True,
            )

            jproc = run_radar(repo, "--json")
            self.assertEqual(jproc.returncode, 0, jproc.stderr)
            stale = json.loads(jproc.stdout)["stale_knowledge"]
            self.assertEqual(len(stale), 8)
            self.assertTrue(any(s["card"].endswith("z_payment_critical.md") for s in stale))

            tproc = run_radar(repo)
            self.assertEqual(tproc.returncode, 0, tproc.stderr)
            self.assertIn("8 total", tproc.stdout)
            self.assertIn("+3 more", tproc.stdout)

    def test_multi_author_hotspot_uses_sublinear_scaling_not_blind_10x_authors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            # Create 10 quiet baseline files so median_touches == 1
            for i in range(10):
                commit_file(repo, f"src/quiet_{i}.py", f"x = {i}\n", f"quiet {i}")

            # 5 distinct authors thrashing src/hot.py 25 times total (5x each, +15/-15 each)
            for idx in range(25):
                author_id = idx % 5
                body = "\n".join(f"line_{j} = {idx}" for j in range(15)) + "\n"
                p = repo / "src" / "hot.py"
                p.write_text(body, encoding="utf-8")
                subprocess.run(["git", "-C", str(repo), "add", "-A"], capture_output=True, env=_clean_env(), check=True)
                subprocess.run(
                    [
                        "git",
                        "-C",
                        str(repo),
                        "-c",
                        f"user.name=Dev{author_id}",
                        "-c",
                        f"user.email=dev{author_id}@kratos.local",
                        "commit",
                        "-m",
                        f"thrash {idx}",
                    ],
                    capture_output=True,
                    env=_clean_env(),
                    check=True,
                )

            proc = run_radar(repo, "--json")
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["authors"], 6)
            self.assertTrue(
                any(o["type"] == "HOTSPOT_CHURN_OUTLIER" and "src/hot.py" in o["detail"] for o in data["outliers"]),
                data["outliers"],
            )

    def test_redteam_dot_slash_anchor_merge_updated_card_and_backlog_date_or_second_table(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_file(repo, "src/auth.py", "v = 1\n", "init auth")
            commit_file(
                repo,
                "kratos/knowledge/auth.md",
                "---\nanchors: [./src/auth.py]\n---\n# Auth\n",
                "add dot-slash anchor card",
            )
            # Modify anchored file -> ./src/auth.py must still flag stale
            commit_file(repo, "src/auth.py", "v = 2\n", "edit auth")
            p1 = run_radar(repo, "--json")
            self.assertEqual(p1.returncode, 0, p1.stderr)
            self.assertTrue(
                any(s["card"].endswith("auth.md") for s in json.loads(p1.stdout)["stale_knowledge"])
            )

            # Update card + code together on side branch and merge into main -> card must NOT be false stale
            env = _clean_env()
            subprocess.run(["git", "-C", str(repo), "checkout", "-b", "sync-card"], capture_output=True, env=env, check=True)
            commit_file(repo, "src/auth.py", "v = 3\n", "auth v3")
            commit_file(
                repo,
                "kratos/knowledge/auth.md",
                "---\nanchors: [./src/auth.py]\n---\n# Auth v3\n",
                "sync card v3",
            )
            subprocess.run(["git", "-C", str(repo), "checkout", "-"], capture_output=True, env=env, check=True)
            subprocess.run(
                ["git", "-C", str(repo), "merge", "--no-ff", "sync-card", "-m", "merge synced card"],
                capture_output=True,
                env=env,
                check=True,
            )
            p2 = run_radar(repo, "--json")
            self.assertEqual(p2.returncode, 0, p2.stderr)
            self.assertEqual(json.loads(p2.stdout)["stale_knowledge"], [])

            # Backlog heading with date (2026/12) + (`cap: 30`) and trailing ## Archive table
            bl_text = (
                "# Actionable Backlog (2026/12) (`cap: 30`)\n\n"
                "| 优先级 | 待办事项 | 来源 |\n"
                "| :--- | :--- | :--- |\n"
                "| P1 | active 1 | a.py:1 |\n"
                "| P1 | active 2 | b.py:2 |\n\n"
                "## Archive\n"
                "| 优先级 | 旧项 | 来源 |\n"
                "| :--- | :--- | :--- |\n"
                "| P2 | archived 1 | old.py:1 |\n"
            )
            commit_file(repo, "kratos/BACKLOG.md", bl_text, "date heading + archive table")
            p3 = run_radar(repo, "--json")
            self.assertEqual(p3.returncode, 0, p3.stderr)
            bl = json.loads(p3.stdout)["backlog"]
            self.assertEqual(bl["cap"], 30)
            self.assertEqual(bl["actual_count"], 2)
            self.assertIsNone(bl["header_count"])
            self.assertFalse(bl["count_drift"])

            # Date AFTER (`cap: 30`) or bare date without cap must NOT hijack cap as 2026/12
            bl_after = (
                "# Actionable Backlog (`cap: 30`) (2026/12)\n\n"
                "| 优先级 | 待办事项 | 来源 |\n"
                "| :--- | :--- | :--- |\n"
                "| P1 | active 1 | a.py:1 |\n"
            )
            commit_file(repo, "kratos/BACKLOG.md", bl_after, "cap before date")
            p4 = run_radar(repo, "--json")
            self.assertEqual(p4.returncode, 0, p4.stderr)
            b4 = json.loads(p4.stdout)["backlog"]
            self.assertEqual(b4["cap"], 30)
            self.assertIsNone(b4["header_count"])
            self.assertFalse(b4["count_drift"])

            bl_date_only = (
                "# Actionable Backlog (2026/12)\n\n"
                "| 优先级 | 待办事项 | 来源 |\n"
                "| :--- | :--- | :--- |\n"
                "| P1 | active 1 | a.py:1 |\n"
            )
            commit_file(repo, "kratos/BACKLOG.md", bl_date_only, "date only heading")
            p5 = run_radar(repo, "--json")
            self.assertEqual(p5.returncode, 0, p5.stderr)
            b5 = json.loads(p5.stdout)["backlog"]
            self.assertEqual(b5["cap"], 30)
            self.assertIsNone(b5["header_count"])
            self.assertFalse(b5["count_drift"])

    def test_redteam_rs_injection_list_backlog_out_of_repo_anchor_and_newest_rejections(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_file(repo, "src/app.py", "x = 1\n", "init")

            # 1. List-style BACKLOG.md emits UNPARSED_LIST_ITEMS warning instead of silent 0/5 OK
            commit_file(
                repo,
                "kratos/BACKLOG.md",
                "# Actionable Backlog (`cap: 5`)\n\n- [ ] item 1\n- [ ] item 2\n- [ ] item 3\n",
                "list backlog",
            )
            p_bl = run_radar(repo)
            self.assertEqual(p_bl.returncode, 0, p_bl.stderr)
            self.assertIn("UNPARSED_LIST_ITEMS: 3", p_bl.stdout)

            # 2. Out-of-repo host anchor must NOT probe host filesystem
            commit_file(
                repo,
                "kratos/knowledge/escape.md",
                "anchors: [C:/Windows/System32/no_such_secret_xyz.txt, ../outside.txt]\n# Escape\n",
                "escape anchor",
            )
            p_anc = run_radar(repo, "--json")
            self.assertEqual(p_anc.returncode, 0, p_anc.stderr)
            self.assertEqual(json.loads(p_anc.stdout)["stale_knowledge"], [])

            # 3. REJECTED-* skips frontmatter and orders newest commit first (breaking lexicographic Top-10)
            old_env = _clean_env()
            old_env["GIT_AUTHOR_DATE"] = "1700000000 +0000"
            old_env["GIT_COMMITTER_DATE"] = "1700000000 +0000"
            (repo / "kratos/decisions/archive").mkdir(parents=True, exist_ok=True)
            (repo / "kratos/decisions/archive/REJECTED-aaa-old.md").write_text(
                "---\nstatus: rejected\n---\n# Old A\nOld premise.\n", encoding="utf-8"
            )
            subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, env=old_env, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "old rej"], check=True, env=old_env, capture_output=True)

            new_env = _clean_env()
            new_env["GIT_AUTHOR_DATE"] = "1760000000 +0000"
            new_env["GIT_COMMITTER_DATE"] = "1760000000 +0000"
            (repo / "kratos/decisions/archive/REJECTED-zzz-new.md").write_text(
                "---\nstatus: rejected\n---\n# New Z\nReal premise after frontmatter.\n", encoding="utf-8"
            )
            subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, env=new_env, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "new rej"], check=True, env=new_env, capture_output=True)

            p_rej = run_radar(repo, "--json")
            rejs = json.loads(p_rej.stdout)["rejected_decisions"]
            self.assertEqual(rejs[0]["file"], "kratos/decisions/archive/REJECTED-zzz-new.md")
            self.assertEqual(rejs[0]["premise"], "Real premise after frontmatter.")

            # 4. Control char `\x1e` in commit subject/email must NOT spoof or mute LEDGER_THRASH
            for i in range(3):
                commit_file(
                    repo,
                    f"docs/note_{i}.txt",
                    f"v{i}\n",
                    f"docs {i}\x1e1\t0\tkratos/decisions/ACTIVE.md",
                )
            p_spoof = run_radar(repo, "--json")
            self.assertEqual(p_spoof.returncode, 0, p_spoof.stdout + p_spoof.stderr)
            self.assertEqual(json.loads(p_spoof.stdout)["outliers"], [])

            for i in range(4):
                commit_file(repo, "kratos/decisions/ACTIVE.md", f"# Active v{i}\n", f"update\x1ev{i}")
            p_thrash = run_radar(repo, "--json")
            self.assertEqual(p_thrash.returncode, 2, p_thrash.stdout + p_thrash.stderr)
            otypes = {o["type"] for o in json.loads(p_thrash.stdout)["outliers"]}
            self.assertIn("LEDGER_THRASH", otypes)

            # 5. `./C:/...` & `/Windows/...` anchors blocked; pre-table rules no false positive;
            #    mixed table+list and numbered list caught; YAML `# comment` frontmatter skipped
            commit_file(
                repo,
                "kratos/knowledge/escape2.md",
                "anchors: [./C:/Windows/System32, /Windows/System32/cmd.exe]\n# Escape2\n",
                "escape anchor 2",
            )
            p_anc2 = run_radar(repo, "--json")
            self.assertEqual(json.loads(p_anc2.stdout)["stale_knowledge"], [])

            commit_file(
                repo,
                "kratos/BACKLOG.md",
                "# Actionable Backlog (`cap: 5`)\nRules:\n- keep 1 line\n\n| P | Item | Ref |\n| :--- | :--- | :--- |\n\n## Archive\n- old item\n",
                "pre-table rules + archive list",
            )
            p_ok_bl = run_radar(repo, "--json")
            self.assertEqual(json.loads(p_ok_bl.stdout)["backlog"]["unparsed_list_items"], 0)

            commit_file(
                repo,
                "kratos/BACKLOG.md",
                "# Actionable Backlog (`cap: 5`)\n\n| P | Item | Ref |\n| :--- | :--- | :--- |\n| P1 | real | a:1 |\n\n- [ ] hidden 1\n1. hidden 2\n",
                "mixed table and list backlog",
            )
            p_mix_bl = run_radar(repo)
            self.assertIn("UNPARSED_LIST_ITEMS: 2", p_mix_bl.stdout)

            (repo / "kratos/decisions/archive/REJECTED-fm.md").write_text(
                "---\n# yaml comment\nstatus: rejected\n---\n# Clean Title\nClean premise.\n",
                encoding="utf-8",
            )
            p_rej2 = run_radar(repo, "--json")
            fm_entry = next(
                e for e in json.loads(p_rej2.stdout)["rejected_decisions"]
                if e["file"].endswith("REJECTED-fm.md")
            )
            self.assertEqual(fm_entry["title"], "Clean Title")
            self.assertEqual(fm_entry["premise"], "Clean premise.")


if __name__ == "__main__":
    unittest.main()
