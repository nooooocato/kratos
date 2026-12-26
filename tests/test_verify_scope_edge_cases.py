#!/usr/bin/env python3
"""Edge-case unit tests for Kratos verify_scope.py (line separators, globs, gitattributes, hints)."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from git_fixture import commit_files, init_repo, run_git, run_scope


class VerifyScopeEdgeCaseTests(unittest.TestCase):
    def test_control_and_unicode_line_separators_cannot_desync_hunk_counts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(
                repo,
                {
                    "src/a.rs": "fn ok() {}\n",
                    "src/b.ts": "export const x = 1;\n",
                    "tests/a.test.ts": "expect(1);\nexpect(2);\nexpect(3);\n",
                },
                "init",
            )
            # Write raw bytes with \x0c, bare \r, and \u2028 to test strict LF hunk parsing
            (repo / "src" / "a.rs").write_bytes(
                b'fn ok() {\n  let s = "\x0c+1\x0c+2\r+3";\n  #[ignore]\n  todo!("hidden");\n}\n'
            )
            (repo / "src" / "b.ts").write_text(
                'export const a = "\u2028"; it.skip("hidden", () => {});\n',
                encoding="utf-8",
            )
            (repo / "tests" / "a.test.ts").write_bytes(
                b"// \x0c+expect(\x0c+expect(\x0c+expect(\n\n\n\n"
            )
            run_git(repo, "add", "-A")
            run_git(repo, "commit", "-m", "sneaky line separators")

            proc = run_scope(
                repo,
                "--base",
                base,
                "--test-glob",
                "tests/*",
                "--guard",
                "#[ignore]",
                "--guard",
                "todo!(",
                "--guard",
                "it.skip",
                "--assert",
                "expect(",
                "--json",
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            flag_pairs = {(f["type"], f["file"]) for f in data["red_flags"]}
            self.assertIn(("GUARD_HIT", "src/a.rs"), flag_pairs)
            self.assertIn(("GUARD_HIT", "src/b.ts"), flag_pairs)
            self.assertIn(("ASSERTION_DROP", "tests/a.test.ts"), flag_pairs)

    def test_recursive_double_star_globs_match_direct_root_and_nested_tests(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(
                repo,
                {
                    "a.test.ts": "expect(1);\nexpect(2);\n",
                    "tests/b.test.ts": "expect(1);\nexpect(2);\n",
                    "pkg/tests/c.test.ts": "expect(1);\nexpect(2);\n",
                },
                "init",
            )
            commit_files(
                repo,
                {
                    "a.test.ts": "expect(1);\n",
                    "tests/b.test.ts": "expect(1);\n",
                    "pkg/tests/c.test.ts": "expect(1);\n",
                },
                "drop assertions across nesting levels",
            )
            p1 = run_scope(
                repo, "--base", base, "--test-glob", "**/*.test.ts", "--assert", "expect(", "--json"
            )
            self.assertEqual(p1.returncode, 2, p1.stdout + p1.stderr)
            d1 = json.loads(p1.stdout)
            self.assertEqual(
                set(d1["test_files"]),
                {"a.test.ts", "tests/b.test.ts", "pkg/tests/c.test.ts"},
            )

            p2 = run_scope(
                repo, "--base", base, "--test-glob", "**/tests/*", "--assert", "expect(", "--json"
            )
            self.assertEqual(p2.returncode, 2, p2.stdout + p2.stderr)
            d2 = json.loads(p2.stdout)
            self.assertEqual(set(d2["test_files"]), {"tests/b.test.ts", "pkg/tests/c.test.ts"})

    def test_inline_flag_assert_regex_and_named_groups_do_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"tests/a.test.ts": "ASSERT(1); expect(2);\n"}, "init")
            commit_files(repo, {"tests/a.test.ts": "expect(2);\n"}, "drop ASSERT")
            proc = run_scope(
                repo,
                "--base",
                base,
                "--test-glob",
                "tests/*",
                "--assert",
                "expect(",
                "--assert",
                "re:(?i)assert\\(",
                "--json",
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(len(data["red_flags"]), 1)
            self.assertIn("(-2 / +1)", data["red_flags"][0]["detail"])

    def test_subdir_repo_diff_relative_and_worktree_leading_space(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            run_git(repo, "config", "diff.relative", "true")
            base = commit_files(
                repo,
                {"sub/a.rs": "fn a() {}\n", "other/b.rs": "fn b() {}\n"},
                "init",
            )
            commit_files(
                repo,
                {
                    "sub/a.rs": "fn a() {\n  let x = 1;\n  let y = 2;\n}\n",
                    "other/b.rs": 'fn b() { todo!("outside sub"); }\n',
                },
                "edit both sub and other",
            )
            # Passing --repo <subdir> must normalize to repo root and ignore diff.relative=true
            p1 = run_scope(
                repo / "sub",
                "--base",
                base,
                "--guard",
                "todo!(",
                "--max-lines",
                "2",
                "--json",
            )
            self.assertEqual(p1.returncode, 2, p1.stdout + p1.stderr)
            d1 = json.loads(p1.stdout)
            self.assertEqual([f["file"] for f in d1["red_flags"]], ["other/b.rs"])
            self.assertEqual([o["file"] for o in d1["oversized_files"]], ["sub/a.rs"])

            # Untracked file with leading space in --worktree from subdir
            (repo / " leading.rs").write_text('fn z() { todo!("lead"); }\n', encoding="utf-8")
            p2 = run_scope(repo / "sub", "--worktree", "--guard", "todo!(", "--json")
            self.assertEqual(p2.returncode, 2, p2.stdout + p2.stderr)
            d2 = json.loads(p2.stdout)
            self.assertEqual([f["file"] for f in d2["red_flags"]], [" leading.rs"])

    def test_gitattributes_binary_on_test_file_triggers_attention(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(
                repo, {"tests/a.test.ts": "expect(1).toBe(1);\nexpect(2).toBe(2);\n"}, "init"
            )
            commit_files(
                repo,
                {
                    ".gitattributes": "tests/*.test.ts binary\n",
                    "tests/a.test.ts": "// wiped\n",
                },
                "hide test diff via gitattributes",
            )
            proc = run_scope(
                repo,
                "--base",
                base,
                "--test-glob",
                "tests/*",
                "--assert",
                "expect(",
                "--json",
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertTrue(
                any(
                    f["type"] == "BINARY_TEST_FILE" and f["file"] == "tests/a.test.ts"
                    for f in data["red_flags"]
                )
            )

    def test_suppress_blank_empty_and_inter_hunk_context_cannot_desync_hunks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            run_git(repo, "config", "diff.suppressBlankEmpty", "true")
            run_git(repo, "config", "diff.interHunkContext", "10")
            base = commit_files(
                repo,
                {
                    "a.md": "line 1\n\nline 3\n\nline 5\n",
                    "tests/t.test.ts": "expect(1);\nexpect(2);\n",
                },
                "init",
            )
            commit_files(
                repo,
                {
                    "a.md": "line 1 changed\n\nline 3\n\nline 5 changed\n",
                    "tests/t.test.ts": "expect(1);\n",
                },
                "edit md with blank context and drop test assertion",
            )
            proc = run_scope(
                repo, "--base", base, "--test-glob", "tests/*", "--assert", "expect(", "--json"
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertTrue(
                any(
                    f["type"] == "ASSERTION_DROP" and f["file"] == "tests/t.test.ts"
                    for f in data["red_flags"]
                )
            )

    def test_masked_text_gitattributes_caught_while_real_binary_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"src/app.rs": "fn main() {}\n"}, "init")
            (repo / ".gitattributes").write_text("src/** -diff\n", encoding="utf-8")
            (repo / "src" / "app.rs").write_text('fn main() { todo!("hidden"); }\n', encoding="utf-8")
            (repo / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
            run_git(repo, "add", "-A")
            run_git(repo, "commit", "-m", "mask src and add real png")

            proc = run_scope(repo, "--base", base, "--guard", "todo!(", "--json")
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            flags = json.loads(proc.stdout)["red_flags"]
            self.assertTrue(any(f["type"] == "MASKED_TEXT_FILE" and f["file"] == "src/app.rs" for f in flags))
            self.assertFalse(any(f["file"] == "logo.png" for f in flags))

    def test_real_binary_test_fixture_does_not_false_positive_binary_test_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"tests/test_ui.py": "assert True\n"}, "init")
            (repo / "tests" / "fixtures").mkdir(parents=True, exist_ok=True)
            (repo / "tests" / "fixtures" / "expected.png").write_bytes(
                b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            )
            (repo / "tests" / "test_ui.py").write_text("assert True\nassert 1 == 1\n", encoding="utf-8")
            run_git(repo, "add", "-A")
            run_git(repo, "commit", "-m", "add real png fixture and assertion")

            proc = run_scope(
                repo, "--base", base, "--test-glob", "**/tests/*", "--assert", "assert ", "--json"
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["status"], "CLEAN")
            self.assertEqual(data["red_flags"], [])

    def test_dirty_worktree_zero_test_glob_and_ignore_all_cannot_fake_clean(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            c0 = commit_files(repo, {"src/a.py": "x = 1\n"}, "c0")
            c1 = commit_files(repo, {"src/a.py": "x = 2\n", "tests/t.py": "assert 1\n"}, "c1")

            # Wrong-case --test-glob matches 0 files -> FACTS_ONLY (NOT CLEAN) + hint
            p_miss = run_scope(
                repo, "--base", c0, "--test-glob", "Tests/*", "--assert", "assert", "--json"
            )
            self.assertEqual(p_miss.returncode, 0, p_miss.stdout + p_miss.stderr)
            d_miss = json.loads(p_miss.stdout)
            self.assertEqual(d_miss["status"], "FACTS_ONLY")
            self.assertTrue(any("matched 0" in h for h in d_miss["hints"]))

            # --ignore-glob "*" + --guard -> FACTS_ONLY (NOT CLEAN)
            p_ign = run_scope(
                repo, "--base", c0, "--ignore-glob", "*", "--guard", "todo", "--json"
            )
            self.assertEqual(p_ign.returncode, 0, p_ign.stdout + p_ign.stderr)
            self.assertEqual(json.loads(p_ign.stdout)["status"], "FACTS_ONLY")

            # Dirty worktree while auditing HEAD -> DIRTY_WORKTREE (exit 2)
            (repo / "src" / "a.py").write_text("x = 999\n", encoding="utf-8")
            p_dirty = run_scope(repo, "--base", c0, "--guard", "todo", "--json")
            self.assertEqual(p_dirty.returncode, 2, p_dirty.stdout + p_dirty.stderr)
            self.assertTrue(
                any(f["type"] == "DIRTY_WORKTREE" for f in json.loads(p_dirty.stdout)["red_flags"])
            )

            # Historical --head (not current HEAD) with dirty worktree does NOT false-alarm DIRTY_WORKTREE
            c2 = commit_files(repo, {"src/a.py": "x = 3\n"}, "c2")
            (repo / "src" / "a.py").write_text("x = 4\n", encoding="utf-8")
            p_hist = run_scope(repo, "--base", c0, "--head", c1, "--guard", "todo", "--json")
            self.assertEqual(p_hist.returncode, 0, p_hist.stdout + p_hist.stderr)
            self.assertNotEqual(c1, c2)
            self.assertEqual(json.loads(p_hist.stdout)["status"], "CLEAN")

    def test_assert_zero_hit_reports_counts_and_literal_regex_hint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            c0 = commit_files(repo, {"tests/test_app.py": "def test_a():\n    pass\n"}, "init")
            commit_files(
                repo,
                {"tests/test_app.py": "def test_a():\n    self.assertEqual(1, 1)\n"},
                "add unittest assertion",
            )
            p_bad = run_scope(
                repo, "--base", c0, "--test-glob", "tests/*", "--assert", r"self\.assert", "--json"
            )
            self.assertEqual(p_bad.returncode, 0, p_bad.stdout + p_bad.stderr)
            d_bad = json.loads(p_bad.stdout)
            self.assertEqual(d_bad["counts"]["assertions_added"], 0)
            self.assertEqual(d_bad["counts"]["assertions_removed"], 0)
            self.assertTrue(any("matched 0 lines (+0/-0)" in h and "re:" in h for h in d_bad["hints"]))

            p_bad_txt = run_scope(repo, "--base", c0, "--test-glob", "tests/*", "--assert", r"self\.assert")
            self.assertIn("assertions: +0/-0", p_bad_txt.stdout)

            p_ok = run_scope(
                repo, "--base", c0, "--test-glob", "tests/*", "--assert", "self.assert", "--json"
            )
            self.assertEqual(p_ok.returncode, 0, p_ok.stdout + p_ok.stderr)
            d_ok = json.loads(p_ok.stdout)
            self.assertEqual(d_ok["counts"]["assertions_added"], 1)
            self.assertEqual(d_ok["counts"]["assertions_removed"], 0)
            self.assertFalse(any("matched 0 lines (+0/-0)" in h for h in d_ok["hints"]))


if __name__ == "__main__":
    unittest.main()
