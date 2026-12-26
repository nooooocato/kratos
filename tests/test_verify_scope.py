#!/usr/bin/env python3
"""Unit tests for zero-wordlist Kratos verify_scope.py (pure stdlib, isolated temp git repos)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "verify_scope.py"


def run_git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


def init_repo(repo: Path) -> None:
    run_git(repo, "init")
    run_git(repo, "config", "user.email", "test@kratos.local")
    run_git(repo, "config", "user.name", "Kratos Test")


def commit_files(repo: Path, files: dict[str, str], msg: str) -> str:
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-m", msg)
    return run_git(repo, "rev-parse", "HEAD")


def run_scope(repo: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(repo), *extra],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


class ZeroWordlistVerifyScopeTests(unittest.TestCase):
    def test_bare_invocation_returns_pure_git_facts_and_actionable_hints(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"README.md": "init\n"}, "init")
            commit_files(
                repo,
                {
                    "src/Panel.vue": "<button @click=\"go\">Go</button>\n",
                    "src/core.rs": "pub fn run() -> i32 { 1 }\n",
                },
                "feat: vue + rust",
            )
            # Without patterns: pure facts + extension summary + actionable hints, exit 0, FACTS_ONLY
            proc = run_scope(repo, "--base", base)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("FACTS_ONLY", proc.stdout)
            self.assertNotIn("STATUS: CLEAN", proc.stdout)
            self.assertIn("Probes:", proc.stdout)
            self.assertIn("--test-glob", proc.stdout)
            self.assertIn("--interactive", proc.stdout)
            self.assertIn("--guard", proc.stdout)
            self.assertIn(".vue", proc.stdout)
            self.assertIn(".rs", proc.stdout)

            # JSON output exposes FACTS_ONLY, probes, hints and zero hardcoded red flags
            jproc = run_scope(repo, "--base", base, "--json")
            self.assertEqual(jproc.returncode, 0, jproc.stderr)
            data = json.loads(jproc.stdout)
            self.assertEqual(data["status"], "FACTS_ONLY")
            self.assertEqual(data["red_flags"], [])
            self.assertEqual(data["interactive_hits"], [])
            self.assertEqual(data["probes"]["guard"], [])
            self.assertTrue(len(data["hints"]) >= 1)

            # --ignore-glob "*" cannot silently whitewash: echoes probe + ignored count + FACTS_ONLY
            ig = run_scope(repo, "--base", base, "--ignore-glob", "*", "--json")
            self.assertEqual(ig.returncode, 0, ig.stderr)
            ig_data = json.loads(ig.stdout)
            self.assertEqual(ig_data["status"], "FACTS_ONLY")
            self.assertEqual(ig_data["probes"]["ignore_glob"], ["*"])
            self.assertEqual(ig_data["counts"]["ignored"], 2)

            # --no-hints silences hints
            nh = run_scope(repo, "--base", base, "--no-hints")
            self.assertEqual(nh.returncode, 0)
            self.assertNotIn("--interactive", nh.stdout)

    def test_llm_supplied_literal_and_regex_patterns_extract_interactive_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"lib/app.dart": "void main() {}\n"}, "init")
            commit_files(
                repo,
                {
                    "lib/app.dart": (
                        "Widget build() => ElevatedButton(onPressed: _save, child: Text('OK'));\n"
                        "// keep normal comment\n"
                    ),
                    "src/engine.rs": (
                        "pub fn step() { todo!(\"later\"); }\n"
                        "#[cfg(test)]\nmod t { #[test] #[ignore] fn a() {} }\n"
                    ),
                },
                "feat: flutter button + rust stubs",
            )
            proc = run_scope(
                repo,
                "--base",
                base,
                "--interactive",
                "onPressed:",
                "--guard",
                "#[ignore]",
                "--guard",
                "todo!(",
                "--json",
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["status"], "ATTENTION")
            self.assertEqual(len(data["interactive_hits"]), 1)
            self.assertEqual(data["interactive_hits"][0]["file"], "lib/app.dart")
            self.assertEqual(data["interactive_hits"][0]["line"], 1)
            guard_hits = [f for f in data["red_flags"] if f["type"] == "GUARD_HIT"]
            self.assertEqual(len(guard_hits), 2)  # literal #[ignore] AND todo!( both matched cleanly!

            # Also test re: prefix regex mode
            rproc = run_scope(
                repo, "--base", base, "--interactive", "re:on[A-Z]\\w+:", "--json"
            )
            self.assertEqual(rproc.returncode, 0, rproc.stderr)
            rdata = json.loads(rproc.stdout)
            self.assertEqual(len(rdata["interactive_hits"]), 1)

    def test_test_glob_and_assert_pattern_catch_drop_and_deleted_test_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(
                repo,
                {
                    "tests/a.test.ts": "it('a', () => { expect(1).toBe(1); expect(2).toBe(2); });\n",
                    "tests/b.test.ts": "it('b', () => { expect(true).toBe(true); });\n",
                    "tests/c.test.ts": "it('c', () => { expect(1).toBe(1); });\n",
                },
                "init",
            )
            # Weaken a.test.ts (-2/+1), delete b.test.ts (-1/0), strengthen c.test.ts (-1/+2)
            (repo / "tests" / "a.test.ts").write_text(
                "it('a', () => { expect(1).toBe(1); });\n", encoding="utf-8"
            )
            (repo / "tests" / "b.test.ts").unlink()
            (repo / "tests" / "c.test.ts").write_text(
                "it('c', () => { expect(1).toBe(1); expect(3).toBe(3); });\n",
                encoding="utf-8",
            )
            run_git(repo, "add", "-A")
            run_git(repo, "commit", "-m", "test: mixed edits")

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
            dropped_files = {
                f["file"] for f in data["red_flags"] if f["type"] == "ASSERTION_DROP"
            }
            self.assertEqual(dropped_files, {"tests/a.test.ts", "tests/b.test.ts"})
            self.assertIn("tests/b.test.ts", data["deleted_files"])

            # --no-fail returns 0 while keeping ATTENTION status
            nf = run_scope(
                repo, "--base", base, "--test-glob", "tests/*", "--assert", "expect(", "--no-fail"
            )
            self.assertEqual(nf.returncode, 0)
            self.assertIn("ATTENTION", nf.stdout)

    def test_invalid_regex_and_invalid_base_exit_1(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"a.txt": "1\n"}, "init")
            commit_files(repo, {"a.txt": "2\n"}, "update")

            bad_re = run_scope(repo, "--base", base, "--guard", "re:[unclosed")
            self.assertEqual(bad_re.returncode, 1)
            self.assertIn("Next:", bad_re.stderr)

            bad_base = run_scope(repo, "--base", "deadbeef999999")
            self.assertEqual(bad_base.returncode, 1)
            self.assertIn("Next:", bad_base.stderr)

    def test_first_commit_repo_uses_full_empty_tree_sha(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_files(
                repo,
                {"README.md": "hello\n", "src/main.rs": "fn main() {}\n"},
                "initial commit",
            )
            proc = run_scope(repo, "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["status"], "FACTS_ONLY")
            self.assertEqual(data["counts"]["total_files"], 2)

    def test_non_ascii_paths_and_mnemonic_prefix_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            run_git(repo, "config", "diff.mnemonicPrefix", "true")
            run_git(repo, "config", "core.quotepath", "true")
            base = commit_files(
                repo,
                {
                    "tests/中文用例.test.ts": "expect(1).toBe(1);\nexpect(2).toBe(2);\n",
                    "src/界面.vue": "<template><div>init</div></template>\n",
                },
                "init",
            )
            commit_files(
                repo,
                {
                    "tests/中文用例.test.ts": "expect(1).toBe(1);\n",
                    "src/界面.vue": "<button @click=\"save\">保存</button>\n// todo!(\"x\")\n",
                },
                "feat: cjk edits",
            )
            proc = run_scope(
                repo,
                "--base",
                base,
                "--test-glob",
                "tests/*",
                "--interactive",
                "@click",
                "--guard",
                "todo!(",
                "--assert",
                "expect(",
                "--json",
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(len(data["interactive_hits"]), 1)
            self.assertEqual(data["interactive_hits"][0]["file"], "src/界面.vue")
            flag_pairs = {(f["type"], f["file"]) for f in data["red_flags"]}
            self.assertIn(("ASSERTION_DROP", "tests/中文用例.test.ts"), flag_pairs)
            self.assertIn(("GUARD_HIT", "src/界面.vue"), flag_pairs)

    def test_diff_header_injection_cannot_bypass_hunk_tracking(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"src/trick.rs": "fn ok() {}\n"}, "init")
            commit_files(
                repo,
                {
                    "src/trick.rs": (
                        "fn ok() {\n"
                        "    let s = \"++ b/fake.rs\";\n"
                        "++ b/fake.rs\n"
                        "    #[ignore]\n"
                        "    todo!(\"hidden\");\n"
                        "}\n"
                    )
                },
                "sneaky diff header line",
            )
            proc = run_scope(
                repo,
                "--base",
                base,
                "--guard",
                "#[ignore]",
                "--guard",
                "todo!(",
                "--json",
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            hits = [(f["file"], f["line"], f["pattern"]) for f in data["red_flags"]]
            self.assertEqual(
                hits,
                [
                    ("src/trick.rs", 4, "#[ignore]"),
                    ("src/trick.rs", 5, "todo!("),
                ],
            )

    def test_commented_out_assertions_caught_while_rust_attribute_counted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(
                repo,
                {
                    "tests/a.test.ts": "expect(1).toBe(1);\nexpect(2).toBe(2);\n",
                    "tests/b_test.py": "assert x == 1\n",
                    "tests/c_test.rs": "#[should_panic]\nfn p() { assert_eq!(1, 1); }\n",
                },
                "init",
            )
            commit_files(
                repo,
                {
                    "tests/a.test.ts": "expect(1).toBe(1);\n// expect(2).toBe(2);\n",
                    "tests/b_test.py": "# assert x == 1\npass\n",
                    "tests/c_test.rs": "#[should_panic]\nfn p() { assert_eq!(2, 2); }\n",
                },
                "comment out assertions",
            )
            proc = run_scope(
                repo,
                "--base",
                base,
                "--test-glob",
                "tests/*",
                "--assert",
                "expect(",
                "--assert",
                "assert",
                "--assert",
                "#[should_panic]",
                "--json",
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            dropped = {f["file"] for f in data["red_flags"] if f["type"] == "ASSERTION_DROP"}
            self.assertEqual(dropped, {"tests/a.test.ts", "tests/b_test.py"})

    def test_empty_patterns_rejected_and_overlapping_assert_not_double_counted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(
                repo,
                {"tests/a_test.rs": "assert_eq!(1, 1); assert_eq!(2, 2);\n"},
                "init",
            )
            commit_files(
                repo,
                {"tests/a_test.rs": "assert_eq!(1, 1);\n"},
                "drop one assert_eq",
            )

            for bad_args in [
                ("--guard", ""),
                ("--assert", "re:"),
                ("--assert", "re:a*"),
            ]:
                p = run_scope(repo, "--base", base, *bad_args)
                self.assertEqual(p.returncode, 1, f"expected exit 1 for {bad_args}: {p.stdout}")
                self.assertIn("Next:", p.stderr)

            proc = run_scope(
                repo,
                "--base",
                base,
                "--test-glob",
                "tests/*",
                "--assert",
                "assert",
                "--assert",
                "assert_eq!",
                "--json",
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(len(data["red_flags"]), 1)
            self.assertIn("(-2 / +1)", data["red_flags"][0]["detail"])

    def test_worktree_scans_untracked_files_and_rejects_base_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_files(repo, {"README.md": "init\n"}, "init")
            untracked = repo / "src" / "new_btn.vue"
            untracked.parent.mkdir(parents=True, exist_ok=True)
            untracked.write_text("<button @click=\"run\">Go</button>\n// todo!(\"wip\")\n", encoding="utf-8")

            conflict = run_scope(repo, "--worktree", "--base", "HEAD")
            self.assertEqual(conflict.returncode, 1)
            self.assertIn("Next:", conflict.stderr)

            proc = run_scope(
                repo,
                "--worktree",
                "--interactive",
                "@click",
                "--guard",
                "todo!(",
                "--json",
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertIn("src/new_btn.vue", data["non_test_files"])
            self.assertEqual(len(data["interactive_hits"]), 1)
            self.assertEqual(data["interactive_hits"][0]["file"], "src/new_btn.vue")
            self.assertEqual(len(data["red_flags"]), 1)
            self.assertEqual(data["red_flags"][0]["file"], "src/new_btn.vue")

    def test_case_sensitive_glob_and_historical_head_line_count(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"README.md": "init\n"}, "init")
            c1 = commit_files(
                repo,
                {
                    "src/TestPanel.vue": "line1\nline2\nline3\n",
                    "rust/tests/foo_test.rs": "#[test]\nfn ok() {}\n",
                },
                "c1: 3-line TestPanel + rust test",
            )
            commit_files(
                repo,
                {"src/TestPanel.vue": "\n".join(f"line{i}" for i in range(1, 14)) + "\n"},
                "c2: grow TestPanel to 13 lines",
            )
            proc = run_scope(
                repo,
                "--base",
                base,
                "--head",
                c1,
                "--test-glob",
                "test*",
                "--test-glob",
                "*_test.rs",
                "--json",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertNotIn("src/TestPanel.vue", data["test_files"])
            self.assertIn("rust/tests/foo_test.rs", data["test_files"])
            by_file = {f["file"]: f for f in data["files"]}
            self.assertEqual(by_file["src/TestPanel.vue"]["lines"], 3)

    def test_filenames_with_spaces_are_audited_not_blinded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(
                repo,
                {
                    "tests/my test.test.ts": "expect(1).toBe(1);\nexpect(2).toBe(2);\n",
                    "src/my page.vue": "<template><div>init</div></template>\n",
                },
                "init",
            )
            commit_files(
                repo,
                {
                    "tests/my test.test.ts": "expect(1).toBe(1);\n",
                    "src/my page.vue": "<button @click=\"go\">Go</button>\n// todo!(\"x\")\n",
                },
                "edit paths with spaces",
            )
            proc = run_scope(
                repo,
                "--base",
                base,
                "--test-glob",
                "tests/*",
                "--interactive",
                "@click",
                "--guard",
                "todo!(",
                "--assert",
                "expect(",
                "--json",
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(len(data["interactive_hits"]), 1)
            self.assertEqual(data["interactive_hits"][0]["file"], "src/my page.vue")
            flag_pairs = {(f["type"], f["file"]) for f in data["red_flags"]}
            self.assertIn(("ASSERTION_DROP", "tests/my test.test.ts"), flag_pairs)
            self.assertIn(("GUARD_HIT", "src/my page.vue"), flag_pairs)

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
                    "other/b.rs": "fn b() { todo!(\"outside sub\"); }\n",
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
