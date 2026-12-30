#!/usr/bin/env python3
"""Unit tests for zero-wordlist Kratos verify_scope.py (pure stdlib, isolated temp git repos)."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from git_fixture import commit_files, init_repo, run_git, run_scope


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
            base_first = run_git(repo, "rev-parse", "HEAD")
            commit_files(repo, {"README.md": "v2\n"}, "v2")
            untracked = repo / "src" / "new_btn.vue"
            untracked.parent.mkdir(parents=True, exist_ok=True)
            untracked.write_text("<button @click=\"run\">Go</button>\n// todo!(\"wip\")\n", encoding="utf-8")

            # --worktree --base HEAD is accepted as a no-op alias; non-HEAD --base still exits 1
            conflict = run_scope(repo, "--worktree", "--base", base_first)
            self.assertEqual(conflict.returncode, 1)
            self.assertIn("Next:", conflict.stderr)

            head_alias = run_scope(repo, "--worktree", "--base", "HEAD", "--guard", "todo!(", "--json")
            self.assertEqual(head_alias.returncode, 2, head_alias.stdout + head_alias.stderr)
            self.assertIn("src/new_btn.vue", json.loads(head_alias.stdout)["non_test_files"])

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

    def test_review_fix_reflow_required_is_non_blocking_advisory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"src/a.py": "x = 1\n"}, "init")
            # 1. Pure kratos/ governance & [red_lock] commits do not inflate fix_commits count
            red_sha = commit_files(repo, {"tests/red_test.py": "assert True\n"}, "test: red lock")
            commit_files(
                repo,
                {"kratos/tracks/t1/plan.md": f"- [red_lock: {red_sha[:7]}]\n"},
                "chore(kratos): record red lock",
            )
            commit_files(repo, {"src/a.py": "x = 2\n"}, "fix round 1")
            c2 = commit_files(repo, {"src/b.py": "y = 1\n"}, "fix round 2")
            c2_gov = commit_files(
                repo,
                {"kratos/tracks/t1/plan.md": f"- [red_lock: {red_sha[:7]}]\n- [checkpoint: {c2[:7]}]\n"},
                "chore(kratos): checkpoint",
            )

            # Within default thresholds (2 real code-fix commits; 2 governance + 1 red_lock excluded) -> no reflow notice
            ok_proc = run_scope(
                repo,
                "--base",
                base,
                "--head",
                c2_gov,
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--review-fix",
                "--json",
            )
            self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr)
            ok_data = json.loads(ok_proc.stdout)
            self.assertEqual(ok_data["reflow_notices"], [])
            self.assertEqual(ok_data["counts"]["fix_commits"], 2)

            # 2. Exceeding commit threshold (3 real code-fix commits > 2) -> REFLOW_REQUIRED advisory, exit 0 (non-blocking!)
            commit_files(repo, {"src/c.py": "z = 1\n"}, "fix round 3")
            c3_proc = run_scope(
                repo,
                "--base",
                base,
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--review-fix",
                "--json",
            )
            self.assertEqual(c3_proc.returncode, 0, c3_proc.stdout + c3_proc.stderr)
            c3_data = json.loads(c3_proc.stdout)
            self.assertEqual(c3_data["status"], "FACTS_ONLY")
            self.assertEqual(c3_data["red_flags"], [])
            self.assertEqual(len(c3_data["reflow_notices"]), 1)
            self.assertEqual(c3_data["reflow_notices"][0]["type"], "REFLOW_REQUIRED")
            self.assertEqual(c3_data["reflow_notices"][0]["commits"], 3)

            c3_txt = run_scope(repo, "--base", base, "--review-fix")
            self.assertEqual(c3_txt.returncode, 0)
            self.assertIn("REFLOW_REQUIRED (advisory)", c3_txt.stdout)
            self.assertIn("non-blocking", c3_txt.stdout)

            # 3. Exceeding file threshold (11 files > 10) in 1 commit with active clean --guard -> CLEAN + exit 0 + advisory
            base2 = commit_files(repo, {"src/base2.py": "ok = True\n"}, "base2")
            many_files = {f"src/f{i}.py": f"v = {i}\n" for i in range(11)}
            commit_files(repo, many_files, "big fix commit")
            f11_proc = run_scope(repo, "--base", base2, "--review-fix", "--guard", "todo!(", "--json")
            self.assertEqual(f11_proc.returncode, 0, f11_proc.stdout + f11_proc.stderr)
            f11_data = json.loads(f11_proc.stdout)
            self.assertEqual(f11_data["status"], "CLEAN")
            self.assertEqual(f11_data["red_flags"], [])
            self.assertEqual(len(f11_data["reflow_notices"]), 1)
            self.assertEqual(f11_data["reflow_notices"][0]["files"], 11)

            # 4. Omitting --review-fix on the same 11-file diff emits zero reflow notices
            normal_proc = run_scope(repo, "--base", base2, "--json")
            self.assertEqual(normal_proc.returncode, 0)
            self.assertEqual(json.loads(normal_proc.stdout)["reflow_notices"], [])

            # 5. Invalid thresholds exit 1 with actionable Next: hint
            for bad_flag in (("--max-fix-commits", "0"), ("--max-fix-files", "0")):
                bad_p = run_scope(repo, "--base", base2, "--review-fix", *bad_flag)
                self.assertEqual(bad_p.returncode, 1, bad_flag)
                self.assertIn("Next:", bad_p.stderr)

            # 6. Red-team R2: git mv into kratos/ and symbolic short lock tag must NOT under-count fix commits
            lock3 = commit_files(repo, {"tests/other_lock.py": "assert 1\n"}, "other lock")
            run_git(repo, "tag", "3", lock3)
            base3 = commit_files(repo, {"src/old.py": "v = 1\n"}, "base3")
            (repo / "kratos" / "archive").mkdir(parents=True, exist_ok=True)
            run_git(repo, "mv", "src/old.py", "kratos/archive/old.py")
            run_git(repo, "commit", "-m", "move old code into kratos archive")
            mv_proc = run_scope(repo, "--base", base3, "--locked-from", "3", "--review-fix", "--json")
            self.assertEqual(mv_proc.returncode, 0, mv_proc.stdout + mv_proc.stderr)
            self.assertEqual(json.loads(mv_proc.stdout)["counts"]["fix_commits"], 1)

    def test_worktree_staged_files_no_double_count_and_catch_staged_only_and_ignore_untracked_work(self) -> None:
        """v1.8 regression: staged test refactor must NOT double-count `-` into false ASSERTION_DROP,
        while staged-only reverted tokens and untracked `.work/` hygiene still hold."""
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_files(
                repo,
                {
                    "tests/a.test.ts": "it('a', () => { expect(1).toBe(1); expect(2).toBe(2); });\n",
                    "src/app.py": "x = 1\n",
                },
                "init",
            )
            # 1. Cleanly git-add staged test refactor (-2 / +3 assertions): MUST be CLEAN (never -4 / +3!)
            (repo / "tests" / "a.test.ts").write_text(
                "it('a', () => { expect(10).toBe(10); expect(20).toBe(20); expect(30).toBe(30); });\n",
                encoding="utf-8",
            )
            run_git(repo, "add", "tests/a.test.ts")
            # Untracked `.work/` (without `.gitignore`) must be ignored in --worktree mode
            (repo / ".work").mkdir(parents=True, exist_ok=True)
            (repo / ".work" / "notes.md").write_text("TODO_FORBIDDEN\n", encoding="utf-8")

            p_clean = run_scope(
                repo,
                "--worktree",
                "--test-glob",
                "tests/*",
                "--assert",
                "expect(",
                "--guard",
                "TODO_FORBIDDEN",
                "--json",
            )
            self.assertEqual(p_clean.returncode, 0, p_clean.stdout + p_clean.stderr)
            d_clean = json.loads(p_clean.stdout)
            self.assertEqual(d_clean["status"], "CLEAN")
            self.assertEqual(d_clean["counts"]["assertions_removed"], 2)
            self.assertEqual(d_clean["counts"]["assertions_added"], 3)
            self.assertEqual(d_clean["red_flags"], [])

            # 2. Staged-only forbidden token reverted on disk MUST still be caught in --worktree
            (repo / "src" / "app.py").write_text("x = 1  # BAD_TOKEN\n", encoding="utf-8")
            run_git(repo, "add", "src/app.py")
            run_git(repo, "checkout", "--", "src/app.py")
            p_st = run_scope(repo, "--worktree", "--guard", "BAD_TOKEN", "--json")
            self.assertEqual(p_st.returncode, 2, p_st.stdout + p_st.stderr)
            d_st = json.loads(p_st.stdout)
            self.assertTrue(any(f["type"] == "GUARD_HIT" and f["file"] == "src/app.py" for f in d_st["red_flags"]))

            # 3. Partially staged file (staged BAD_TOKEN + different unstaged edit on disk) still catches BAD_TOKEN
            (repo / "src" / "app.py").write_text("x = 2  # disk edit\n", encoding="utf-8")
            p_div = run_scope(repo, "--worktree", "--guard", "BAD_TOKEN", "--json")
            self.assertEqual(p_div.returncode, 2, p_div.stdout + p_div.stderr)
            d_div = json.loads(p_div.stdout)
            self.assertTrue(any(f["type"] == "GUARD_HIT" and f["file"] == "src/app.py" for f in d_div["red_flags"]))

    def test_worktree_redteam_rm_cached_partial_stage_assertion_drop_and_ignore_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_files(
                repo,
                {
                    "src/app.py": "x = 1\n",
                    "src/ui.vue": "<template>ok</template>\n",
                    "tests/a.test.ts": "expect(1);\nexpect(2);\nexpect(3);\n",
                    "uv.lock": "v1\n",
                },
                "init",
            )
            # 1. [P0-1] `git rm --cached` leaving live file on disk MUST NOT blind guard/interactive/max-lines
            run_git(repo, "rm", "--cached", "src/app.py")
            (repo / "src" / "app.py").write_text(
                '<button @click="evil">Go</button>\ntodo!("BYPASS")\n' + ("x = 1\n" * 805),
                encoding="utf-8",
            )
            p_rmc = run_scope(repo, "--worktree", "--interactive", "@click", "--guard", "todo!(", "--json")
            self.assertEqual(p_rmc.returncode, 2, p_rmc.stdout + p_rmc.stderr)
            d_rmc = json.loads(p_rmc.stdout)
            self.assertNotIn("src/app.py", d_rmc["deleted_files"])
            self.assertTrue(any(f["type"] == "GUARD_HIT" and f["file"] == "src/app.py" for f in d_rmc["red_flags"]))
            self.assertTrue(any(h["file"] == "src/app.py" for h in d_rmc["interactive_hits"]))
            self.assertTrue(any(o["file"] == "src/app.py" for o in d_rmc["oversized_files"]))
            run_git(repo, "reset", "HEAD", "--", "src/app.py")
            run_git(repo, "checkout", "--", "src/app.py")

            # 2. [P0-2a] Partial stage + 1-line comment shift: catches real -3/+2 drop AND deduplicates guard/interactive
            (repo / "tests" / "a.test.ts").write_text("expect(10);\nexpect(20);\n", encoding="utf-8")
            (repo / "src" / "ui.vue").write_text('<button @click="go">Go</button>\ntodo!("x")\n', encoding="utf-8")
            run_git(repo, "add", "tests/a.test.ts", "src/ui.vue")
            (repo / "tests" / "a.test.ts").write_text("// top\nexpect(10);\nexpect(20);\n", encoding="utf-8")
            (repo / "src" / "ui.vue").write_text('<!-- top -->\n<button @click="go">Go</button>\ntodo!("x")\n', encoding="utf-8")
            p_shift = run_scope(
                repo, "--worktree", "--test-glob", "tests/*", "--assert", "expect(", "--interactive", "@click", "--guard", "todo!(", "--json"
            )
            self.assertEqual(p_shift.returncode, 2, p_shift.stdout + p_shift.stderr)
            d_shift = json.loads(p_shift.stdout)
            self.assertTrue(any(f["type"] == "ASSERTION_DROP" for f in d_shift["red_flags"]))
            self.assertEqual(sum(1 for f in d_shift["red_flags"] if f["type"] == "GUARD_HIT"), 1)
            self.assertEqual(len(d_shift["interactive_hits"]), 1)

            # 3. [P0-2b] Staged 2 renamed assertions + 0 assertions on disk -> catches disk ASSERTION_DROP
            (repo / "tests" / "a.test.ts").write_text("expect(10);\nexpect(20);\nexpect(30);\n", encoding="utf-8")
            run_git(repo, "add", "tests/a.test.ts")
            (repo / "tests" / "a.test.ts").write_text("// 0 assertions on disk\n", encoding="utf-8")
            p_wt0 = run_scope(repo, "--worktree", "--test-glob", "tests/*", "--assert", "expect(", "--json")
            self.assertEqual(p_wt0.returncode, 2, p_wt0.stdout + p_wt0.stderr)
            self.assertTrue(any(f["type"] == "ASSERTION_DROP" for f in json.loads(p_wt0.stdout)["red_flags"]))

            # 4. [P0-2c] Staged 0 assertions + restored 3 assertions + extra edit on disk -> catches staged ASSERTION_DROP
            (repo / "tests" / "a.test.ts").write_text("// 0 assertions in index\n", encoding="utf-8")
            run_git(repo, "add", "tests/a.test.ts")
            (repo / "tests" / "a.test.ts").write_text("// restored\nexpect(1);\nexpect(2);\nexpect(3);\n", encoding="utf-8")
            p_idx0 = run_scope(repo, "--worktree", "--test-glob", "tests/*", "--assert", "expect(", "--json")
            self.assertEqual(p_idx0.returncode, 2, p_idx0.stdout + p_idx0.stderr)
            d_idx0 = json.loads(p_idx0.stdout)
            self.assertTrue(any(f["type"] == "ASSERTION_DROP" and "staged index" in f["detail"] for f in d_idx0["red_flags"]))

            # 5. [P2-1] Cleanly staged `--ignore-glob` file counted once, never twice
            (repo / "uv.lock").write_text("v2\n", encoding="utf-8")
            run_git(repo, "add", "uv.lock")
            p_ign = run_scope(repo, "--worktree", "--ignore-glob", "*.lock", "--json")
            self.assertEqual(json.loads(p_ign.stdout)["counts"]["ignored"], 1)

            # 6. [R2 P0] Staged binary wipe of tracked test + plain-text disk decoy MUST fire BINARY_TEST_FILE
            run_git(repo, "reset", "--hard", "HEAD")
            (repo / "tests" / "a.test.ts").write_bytes(b"\x00wiped_assertions")
            run_git(repo, "add", "tests/a.test.ts")
            (repo / "tests" / "a.test.ts").write_text("expect(1);\nexpect(2);\nexpect(3);\nexpect(4);\n", encoding="utf-8")
            p_bw = run_scope(repo, "--worktree", "--test-glob", "tests/*", "--assert", "expect(", "--json")
            self.assertEqual(p_bw.returncode, 2, p_bw.stdout + p_bw.stderr)
            self.assertTrue(any(f["type"] == "BINARY_TEST_FILE" for f in json.loads(p_bw.stdout)["red_flags"]))

            # 7. [R2 P0] Binary HEAD -> plain-text staged-only guard bypass MUST fire MASKED_TEXT_FILE
            run_git(repo, "reset", "--hard", "HEAD")
            (repo / "src" / "payload.dat").write_bytes(b"\x00\x01bin")
            run_git(repo, "add", "src/payload.dat")
            run_git(repo, "commit", "-m", "bin")
            (repo / "src" / "payload.dat").write_text('todo!("STAGED_BYPASS")\n', encoding="utf-8")
            run_git(repo, "add", "src/payload.dat")
            run_git(repo, "checkout", "--", "src/payload.dat")
            p_bt = run_scope(repo, "--worktree", "--guard", "todo!(", "--json")
            self.assertEqual(p_bt.returncode, 2, p_bt.stdout + p_bt.stderr)
            self.assertTrue(any(f["type"] == "MASKED_TEXT_FILE" for f in json.loads(p_bt.stdout)["red_flags"]))

            # 8. [R2 P1] Staged M (+@click + >800L) unlinked on disk MUST still surface interactive & oversized_files
            run_git(repo, "reset", "--hard", "HEAD")
            (repo / "src" / "ui.vue").write_text('<button @click="st">Go</button>\n' + ("<p>x</p>\n" * 805), encoding="utf-8")
            run_git(repo, "add", "src/ui.vue")
            (repo / "src" / "ui.vue").unlink()
            p_su = run_scope(repo, "--worktree", "--interactive", "@click", "--json")
            d_su = json.loads(p_su.stdout)
            self.assertTrue(any(h["file"] == "src/ui.vue" for h in d_su["interactive_hits"]))
            self.assertTrue(any(o["file"] == "src/ui.vue" and o["lines"] > 800 for o in d_su["oversized_files"]))


if __name__ == "__main__":
    unittest.main()
