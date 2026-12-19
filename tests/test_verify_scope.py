#!/usr/bin/env python3
"""Unit tests for Kratos verify_scope.py (pure stdlib, isolated temp git repos)."""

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


class VerifyScopeTests(unittest.TestCase):
    def test_pure_backend_with_inline_tests_is_clean_and_silent_on_ui(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(
                repo,
                {"src/lib.rs": "pub mod math;\n", "src/math.rs": "pub fn add(a: i32, b: i32) -> i32 { a + b }\n"},
                "init",
            )
            commit_files(
                repo,
                {
                    "src/math.rs": (
                        "pub fn add(a: i32, b: i32) -> i32 { a + b }\n"
                        "pub fn sub(a: i32, b: i32) -> i32 { a - b }\n"
                        "#[cfg(test)]\nmod tests {\n  use super::*;\n  #[test]\n  fn t() { assert_eq!(sub(3, 1), 2); }\n}\n"
                    ),
                    "src/types.ts": "export interface Foo { id: string }\n",
                },
                "feat: add sub and types",
            )
            proc = run_scope(repo, "--base", base, "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["status"], "CLEAN")
            self.assertEqual(data["interactive_handlers"], [])
            # src/math.rs has inline #[test], src/types.ts is a trivial type shell -> 0 untested modules
            self.assertEqual(data["untested_source_files"], [])
            self.assertEqual(data["red_flags"], [])

    def test_interactive_surface_extracts_vue_react_and_cli_handlers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"README.md": "hello\n"}, "init")
            commit_files(
                repo,
                {
                    "web/src/Panel.vue": (
                        "<template>\n"
                        "  <button @click=\"save\">Save</button>\n"
                        "  <form @submit.prevent=\"send\"></form>\n"
                        "</template>\n"
                    ),
                    "web/src/Modal.tsx": "export const M = () => <button onClick={close}>X</button>;\n",
                    "cli/main.py": "def build(sp):\n  sp.add_parser('sync')\n",
                },
                "feat: ui and cli",
            )
            proc = run_scope(repo, "--base", base, "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            handlers = data["interactive_handlers"]
            files = {h["file"] for h in handlers}
            self.assertEqual(files, {"web/src/Panel.vue", "web/src/Modal.tsx", "cli/main.py"})
            self.assertEqual(len(handlers), 4)
            # None of those 3 source files had test edits -> flagged in untested_source_files
            self.assertEqual(
                set(data["untested_source_files"]),
                {"web/src/Panel.vue", "web/src/Modal.tsx", "cli/main.py"},
            )

    def test_assertion_drop_and_skip_marker_trigger_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(
                repo,
                {
                    "tests/auth.test.ts": (
                        "it('blocks guest', () => {\n"
                        "  expect(res.status).toBe(403);\n"
                        "  expect(res.body).toContain('denied');\n"
                        "});\n"
                    ),
                },
                "init",
            )
            commit_files(
                repo,
                {
                    "tests/auth.test.ts": (
                        "it.skip('blocks guest', () => {\n"
                        "  expect(res.status).toBe(200);\n"
                        "});\n"
                    ),
                },
                "test: weaken auth",
            )
            proc = run_scope(repo, "--base", base, "--json")
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            flag_types = {f["type"] for f in data["red_flags"]}
            self.assertIn("SKIP_ADDED", flag_types)
            self.assertIn("ASSERTION_DROP", flag_types)

            # --no-fail forces exit 0 while preserving ATTENTION report
            nf = run_scope(repo, "--base", base, "--no-fail")
            self.assertEqual(nf.returncode, 0)
            self.assertIn("ATTENTION", nf.stdout)

    def test_test_refactor_adding_more_assertions_does_not_false_alarm(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(
                repo,
                {"tests/calc.test.ts": "it('a', () => { expect(1).toBe(1); });\n"},
                "init",
            )
            commit_files(
                repo,
                {
                    "tests/calc.test.ts": (
                        "it('a', () => {\n"
                        "  expect(1 + 1).toBe(2);\n"
                        "  expect(2 + 2).toBe(4);\n"
                        "});\n"
                    ),
                },
                "refactor: strengthen test",
            )
            proc = run_scope(repo, "--base", base, "--json")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["red_flags"], [])

    def test_new_stub_marker_triggers_exit_2_and_invalid_base_exits_1(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"src/core.rs": "pub fn f() -> i32 { 1 }\n"}, "init")
            commit_files(
                repo,
                {"src/core.rs": 'pub fn f() -> i32 { todo!("wire later") }\n'},
                "wip: stub",
            )
            proc = run_scope(repo, "--base", base, "--json")
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertTrue(any(f["type"] == "NEW_STUB" for f in data["red_flags"]))

            bad = run_scope(repo, "--base", "deadbeef999999")
            self.assertEqual(bad.returncode, 1)
            self.assertIn("Next:", bad.stderr)

    def test_deleted_test_file_triggers_assertion_drop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(
                repo,
                {"tests/guard.test.ts": "it('checks', () => { expect(true).toBe(true); });\n"},
                "init",
            )
            (repo / "tests" / "guard.test.ts").unlink()
            run_git(repo, "add", "-A")
            run_git(repo, "commit", "-m", "chore: drop guard test")
            proc = run_scope(repo, "--base", base, "--json")
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertTrue(any(f["type"] == "ASSERTION_DROP" for f in data["red_flags"]))

    def test_inline_rust_ignore_caught_and_ordinary_todo_not_noisy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"src/engine.rs": "pub fn run() -> i32 { 1 }\n"}, "init")
            commit_files(
                repo,
                {
                    "src/engine.rs": (
                        "// TODO: optimize allocation later\n"
                        "pub fn run() -> i32 { 2 }\n"
                        "#[cfg(test)]\nmod t {\n  #[test]\n  #[ignore]\n  fn slow() { assert_eq!(1, 1); }\n}\n"
                    )
                },
                "feat: inline ignore + todo comment",
            )
            proc = run_scope(repo, "--base", base, "--json")
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            flag_types = {f["type"] for f in data["red_flags"]}
            self.assertIn("SKIP_ADDED", flag_types)
            self.assertNotIn("NEW_STUB", flag_types)


if __name__ == "__main__":
    unittest.main()
