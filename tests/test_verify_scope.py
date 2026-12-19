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
            # Without patterns: pure facts + extension summary + actionable hints, exit 0
            proc = run_scope(repo, "--base", base)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("--test-glob", proc.stdout)
            self.assertIn("--interactive", proc.stdout)
            self.assertIn("--guard", proc.stdout)
            self.assertIn(".vue", proc.stdout)
            self.assertIn(".rs", proc.stdout)

            # JSON output exposes hints and zero hardcoded red flags
            jproc = run_scope(repo, "--base", base, "--json")
            self.assertEqual(jproc.returncode, 0, jproc.stderr)
            data = json.loads(jproc.stdout)
            self.assertEqual(data["status"], "CLEAN")
            self.assertEqual(data["red_flags"], [])
            self.assertEqual(data["interactive_hits"], [])
            self.assertTrue(len(data["hints"]) >= 1)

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


if __name__ == "__main__":
    unittest.main()
