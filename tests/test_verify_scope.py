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


if __name__ == "__main__":
    unittest.main()
