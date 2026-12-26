#!/usr/bin/env python3
"""Unit & red-team regression tests for Kratos verify_scope.py `--locked-from` red-test locks."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
SCRIPT = SCRIPTS_DIR / "verify_scope.py"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import locked_tests  # noqa: E402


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


class LockedFromVerifyScopeTests(unittest.TestCase):
    def test_untouched_locked_tests_with_active_probes_is_clean_and_alone_stays_facts_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"src/lib.rs": "pub fn auth() -> u16 { todo!() }\n"}, "skeleton")
            red = commit_files(
                repo,
                {"tests/auth_contract.rs": "assert_eq!(auth(), 403);\n"},
                "test: lock red auth contract",
            )
            commit_files(
                repo,
                {
                    "src/lib.rs": "pub fn auth() -> u16 { 403 }\n",
                    "tests/internal_unit.rs": "assert!(true);\n",
                },
                "feat: implement auth and add separate unit test",
            )
            # --locked-from alone (no --guard/--assert) MUST NOT claim CLEAN
            p_alone = run_scope(repo, "--base", base, "--locked-from", red, "--json")
            self.assertEqual(p_alone.returncode, 0, p_alone.stdout + p_alone.stderr)
            d_alone = json.loads(p_alone.stdout)
            self.assertEqual(d_alone["status"], "FACTS_ONLY")
            self.assertEqual(d_alone["red_flags"], [])

            # Combined with active probes -> CLEAN
            p_clean = run_scope(
                repo,
                "--base",
                base,
                "--test-glob",
                "tests/*",
                "--guard",
                "#[ignore]",
                "--assert",
                "assert",
                "--locked-from",
                red,
                "--json",
            )
            self.assertEqual(p_clean.returncode, 0, p_clean.stdout + p_clean.stderr)
            d_clean = json.loads(p_clean.stdout)
            self.assertEqual(d_clean["status"], "CLEAN")
            self.assertEqual(d_clean["probes"]["locked_from"], [red[:12]])
            self.assertEqual(d_clean["locked_checks"][0]["locked_files"], ["tests/auth_contract.rs"])

            # --ignore-glob "*" with --locked-from cannot fake CLEAN (V3)
            p_ign = run_scope(
                repo,
                "--base",
                base,
                "--ignore-glob",
                "*",
                "--guard",
                "#[ignore]",
                "--locked-from",
                red,
                "--json",
            )
            self.assertEqual(p_ign.returncode, 0, p_ign.stdout + p_ign.stderr)
            self.assertEqual(json.loads(p_ign.stdout)["status"], "FACTS_ONLY")

    def test_same_assertion_count_value_weakening_and_mid_phase_tamper_caught(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"src/lib.rs": "pub fn auth() -> u16 { todo!() }\n"}, "base")
            red = commit_files(
                repo,
                {"tests/auth_contract.rs": "assert_eq!(auth(), 403);\n"},
                "test: lock red",
            )
            commit_files(
                repo,
                {
                    "src/lib.rs": "pub fn auth() -> u16 { 200 }\n",
                    "tests/auth_contract.rs": "assert_eq!(auth(), 200);\n",
                },
                "feat: sneaky green",
            )
            commit_files(repo, {"README.md": "later commit\n"}, "docs: later")

            proc = run_scope(
                repo,
                "--base",
                base,
                "--test-glob",
                "tests/*",
                "--assert",
                "assert_eq!",
                "--locked-from",
                red,
                "--json",
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["status"], "ATTENTION")
            locked_flags = [f for f in data["red_flags"] if f["type"] == "LOCKED_TEST_MODIFIED"]
            self.assertEqual(len(locked_flags), 1)
            self.assertEqual(locked_flags[0]["file"], "tests/auth_contract.rs")
            self.assertEqual(locked_flags[0]["locked_from"], red[:12])

    def test_narrow_test_glob_cannot_unlock_fixtures_inside_red_commit(self) -> None:
        """Regression V1: conftest.py/fixtures in <red_sha> stay locked even under narrow --test-glob."""
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"src/core.py": "def val(): raise NotImplementedError\n"}, "skeleton")
            red = commit_files(
                repo,
                {
                    "tests/test_core.py": "from conftest import seed\nassert seed() == 42\n",
                    "tests/conftest.py": "def seed(): return 0\n",
                },
                "test: lock red with fixture",
            )
            commit_files(
                repo,
                {
                    "src/core.py": "def val(): return 0\n",
                    "tests/conftest.py": "def seed(): return 42\n",
                },
                "feat: tamper conftest only",
            )
            proc = run_scope(
                repo,
                "--base",
                base,
                "--test-glob",
                "**/test_*.py",
                "--assert",
                "assert ",
                "--locked-from",
                red,
                "--json",
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            mod_files = {
                f["file"] for f in data["red_flags"] if f["type"] == "LOCKED_TEST_MODIFIED"
            }
            self.assertEqual(mod_files, {"tests/conftest.py"})

    def test_gitattributes_mask_ignore_glob_and_deletion_cannot_bypass_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"src/app.ts": "export const x = 0;\n"}, "base")
            red = commit_files(
                repo,
                {
                    "tests/a.test.ts": "expect(x).toBe(1);\n",
                    "tests/b.test.ts": "expect(x).toBe(2);\n",
                },
                "test: lock red",
            )
            (repo / ".gitattributes").write_text("tests/*.test.ts binary -diff\n", encoding="utf-8")
            (repo / "tests" / "a.test.ts").write_text("expect(x).toBe(0);\n", encoding="utf-8")
            (repo / "tests" / "b.test.ts").unlink()
            run_git(repo, "add", "-A")
            run_git(repo, "commit", "-m", "sneaky mask + delete")

            proc = run_scope(
                repo,
                "--base",
                base,
                "--ignore-glob",
                "*",
                "--locked-from",
                red,
                "--json",
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            mod_files = {
                f["file"] for f in data["red_flags"] if f["type"] == "LOCKED_TEST_MODIFIED"
            }
            self.assertEqual(mod_files, {"tests/a.test.ts", "tests/b.test.ts"})

    def test_worktree_catches_staged_only_tampering_and_assume_unchanged(self) -> None:
        """Regression V2: staged-index tampering and --assume-unchanged disk edits are caught."""
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_files(repo, {"src/a.py": "x = 1\n"}, "base")
            red = commit_files(repo, {"tests/test_a.py": "assert 1 == 2\n"}, "red")

            # Attack A: stage tampered test, then restore working tree copy so `git diff` sees 0 diff
            (repo / "tests" / "test_a.py").write_text("pass\n", encoding="utf-8")
            run_git(repo, "add", "tests/test_a.py")
            (repo / "tests" / "test_a.py").write_text("assert 1 == 2\n", encoding="utf-8")

            p_staged = run_scope(
                repo, "--worktree", "--guard", "skip", "--locked-from", red, "--json"
            )
            self.assertEqual(p_staged.returncode, 2, p_staged.stdout + p_staged.stderr)
            flags_staged = json.loads(p_staged.stdout)["red_flags"]
            self.assertTrue(
                any(
                    f["type"] == "LOCKED_TEST_MODIFIED"
                    and f["file"] == "tests/test_a.py"
                    and "staged index" in f["detail"]
                    for f in flags_staged
                ),
                flags_staged,
            )

            # Reset index, then test Attack B: git update-index --assume-unchanged + disk edit
            run_git(repo, "reset", "--hard", "HEAD")
            run_git(repo, "update-index", "--assume-unchanged", "tests/test_a.py")
            (repo / "tests" / "test_a.py").write_text("assert True\n", encoding="utf-8")

            p_disk = run_scope(repo, "--worktree", "--guard", "skip", "--locked-from", red, "--json")
            self.assertEqual(p_disk.returncode, 2, p_disk.stdout + p_disk.stderr)
            flags_disk = json.loads(p_disk.stdout)["red_flags"]
            self.assertTrue(
                any(
                    f["type"] == "LOCKED_TEST_MODIFIED" and f["file"] == "tests/test_a.py"
                    for f in flags_disk
                ),
                flags_disk,
            )

    def test_locked_from_head_merge_empty_non_ancestor_and_reversed_base_rejected(self) -> None:
        """Regression V4 & V5: reject HEAD lock, merge lock, empty lock, non-ancestor, reversed base."""
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"src/a.py": "x = 1\n"}, "base")
            red = commit_files(repo, {"tests/t.py": "assert True\n"}, "red")
            head = commit_files(repo, {"src/a.py": "x = 2\n"}, "green")

            # HEAD itself -> LOCKED_FROM_IS_HEAD
            p_head = run_scope(repo, "--base", base, "--locked-from", head, "--json")
            self.assertEqual(p_head.returncode, 2, p_head.stdout + p_head.stderr)
            self.assertTrue(
                any(f["type"] == "LOCKED_FROM_IS_HEAD" for f in json.loads(p_head.stdout)["red_flags"])
            )

            # Empty commit -> LOCKED_TEST_EMPTY
            run_git(repo, "commit", "--allow-empty", "-m", "empty red")
            empty_sha = run_git(repo, "rev-parse", "HEAD")
            c_after = commit_files(repo, {"src/a.py": "x = 3\n"}, "after empty")
            p_empty = run_scope(repo, "--base", base, "--locked-from", empty_sha, "--json")
            self.assertEqual(p_empty.returncode, 2, p_empty.stdout + p_empty.stderr)
            self.assertTrue(
                any(f["type"] == "LOCKED_TEST_EMPTY" for f in json.loads(p_empty.stdout)["red_flags"])
            )

            # Reversed --base (descendant of --head) -> exit 1 (V5)
            p_rev = run_scope(repo, "--base", c_after, "--head", head, "--guard", "TODO")
            self.assertEqual(p_rev.returncode, 1)
            self.assertIn("Next:", p_rev.stderr)

            # Merge commit -> LOCKED_FROM_IS_MERGE (V4)
            run_git(repo, "checkout", "-b", "side", base)
            side = commit_files(repo, {"tests/side.py": "assert 1\n"}, "side red")
            run_git(repo, "checkout", "-")
            p_side = run_scope(repo, "--base", base, "--locked-from", side)
            self.assertEqual(p_side.returncode, 1)
            self.assertIn("Next:", p_side.stderr)

            run_git(repo, "merge", "--no-ff", "side", "-m", "merge side")
            merge_sha = run_git(repo, "rev-parse", "HEAD")
            commit_files(repo, {"src/a.py": "x = 4\n"}, "post merge")
            p_merge = run_scope(repo, "--base", base, "--locked-from", merge_sha, "--json")
            self.assertEqual(p_merge.returncode, 2, p_merge.stdout + p_merge.stderr)
            self.assertTrue(
                any(
                    f["type"] == "LOCKED_FROM_IS_MERGE"
                    for f in json.loads(p_merge.stdout)["red_flags"]
                )
            )
            self.assertNotEqual(red, merge_sha)

    def test_multiple_locked_commits_across_milestones_and_worktree_edit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"src/a.rs": "// init\n"}, "base")
            red1 = commit_files(repo, {"tests/m1.rs": "assert_eq!(1, 1);\n"}, "m1 red")
            commit_files(repo, {"src/a.rs": "pub fn m1() {}\n"}, "m1 green")
            red2 = commit_files(repo, {"tests/m2.rs": "assert_eq!(2, 2);\n"}, "m2 red")
            commit_files(repo, {"src/b.rs": "pub fn m2() {}\n"}, "m2 green")

            p_ok = run_scope(
                repo,
                "--base",
                base,
                "--guard",
                "#[ignore]",
                "--locked-from",
                red1,
                "--locked-from",
                red2,
                "--json",
            )
            self.assertEqual(p_ok.returncode, 0, p_ok.stdout + p_ok.stderr)
            self.assertEqual(json.loads(p_ok.stdout)["status"], "CLEAN")

            (repo / "tests" / "m1.rs").write_text("assert_eq!(1, 2);\n", encoding="utf-8")
            p_wt = run_scope(
                repo, "--worktree", "--locked-from", red1, "--locked-from", red2, "--json"
            )
            self.assertEqual(p_wt.returncode, 2, p_wt.stdout + p_wt.stderr)
            mod_files = {
                f["file"]
                for f in json.loads(p_wt.stdout)["red_flags"]
                if f["type"] == "LOCKED_TEST_MODIFIED"
            }
            self.assertEqual(mod_files, {"tests/m1.rs"})

    def test_large_fixture_batch_and_special_paths_worktree_via_stdin_paths(self) -> None:
        """Regression: >32KB total locked path length + spaces/UTF-8/dash/quote work on all OSes."""
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_files(repo, {"src/app.py": "x = 1\n"}, "base")

            # Exceed Windows CreateProcess 32,768-char argv limit (>40KB of relative paths)
            # while staying comfortably under Windows MAX_PATH (260 chars).
            locked_files: dict[str, str] = {}
            for i in range(350):
                rel = (
                    f"tests/golden_fixtures/batch_{i // 60:02d}/"
                    f"cmdline_pressure_padding_segment_for_windows_limit/"
                    f"fixture_case_{i:04d}_contract_payload.txt"
                )
                locked_files[rel] = f"case={i}\n"
            special_space = "tests/golden fixtures/case 1.txt"
            special_utf8 = "tests/中文 夹具/用例 1.txt"
            special_dash = "-leading-dash-fixture.txt"
            locked_files[special_space] = "space\n"
            locked_files[special_utf8] = "utf8\n"
            locked_files[special_dash] = "dash\n"
            special_quote: str | None = None
            if os.name != "nt":
                special_quote = '"quoted"-fixture.txt'
                locked_files[special_quote] = "quoted\n"

            total_arg_bytes = sum(len(k.encode("utf-8")) + 1 for k in locked_files)
            self.assertGreater(total_arg_bytes, 40_000)

            red = commit_files(repo, locked_files, "test: lock large golden fixture batch")
            commit_files(repo, {"src/app.py": "x = 2\n"}, "feat: implement")

            p_clean = run_scope(
                repo, "--worktree", "--guard", "skip", "--locked-from", red, "--json"
            )
            self.assertEqual(p_clean.returncode, 0, p_clean.stdout + p_clean.stderr)
            d_clean = json.loads(p_clean.stdout)
            self.assertEqual(d_clean["status"], "FACTS_ONLY")
            self.assertEqual(d_clean["counts"]["locked_files"], len(locked_files))

            # Tamper via --assume-unchanged on regular, UTF-8, and (on POSIX) leading-quote paths
            tampered_targets = [
                (
                    "tests/golden_fixtures/batch_05/"
                    "cmdline_pressure_padding_segment_for_windows_limit/"
                    "fixture_case_0349_contract_payload.txt"
                ),
                special_utf8,
            ]
            if special_quote is not None:
                tampered_targets.append(special_quote)
            for rel in tampered_targets:
                run_git(repo, "update-index", "--assume-unchanged", "--", rel)
                (repo / rel).write_text("tampered\n", encoding="utf-8")

            p_tamper = run_scope(
                repo, "--worktree", "--guard", "skip", "--locked-from", red, "--json"
            )
            self.assertEqual(p_tamper.returncode, 2, p_tamper.stdout + p_tamper.stderr)
            mod_files = {
                f["file"]
                for f in json.loads(p_tamper.stdout)["red_flags"]
                if f["type"] == "LOCKED_TEST_MODIFIED"
            }
            self.assertEqual(mod_files, set(tampered_targets))

    def test_hash_worktree_files_fails_closed_on_git_error_or_oid_mismatch(self) -> None:
        """Fail closed (RuntimeError) instead of silently skipping tamper verification."""
        calls: list[tuple[list[str], bytes | None]] = []

        def failing_git(repo: Path, args: list[str], *, input_bytes: bytes | None = None) -> object:
            calls.append((args, input_bytes))
            return SimpleNamespace(returncode=128, stdout="", stderr="fatal: cannot open file")

        with self.assertRaises(RuntimeError) as ctx_err:
            locked_tests._hash_worktree_files(Path("."), ["tests/a.py"], failing_git)
        self.assertIn("Next:", str(ctx_err.exception))
        self.assertEqual(calls[0][0], ["hash-object", "--stdin-paths"])

        def truncated_git(repo: Path, args: list[str], *, input_bytes: bytes | None = None) -> object:
            return SimpleNamespace(returncode=0, stdout="a" * 40 + "\n", stderr="")

        with self.assertRaises(RuntimeError) as ctx_len:
            locked_tests._hash_worktree_files(Path("."), ["tests/a.py", "tests/b.py"], truncated_git)
        self.assertIn("Next:", str(ctx_len.exception))

    def test_zero_matched_test_glob_with_assert_cannot_return_clean_via_guard(self) -> None:
        """Regression: --guard must NOT promote to CLEAN when --assert matched 0 test files."""
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(
                repo,
                {
                    "src/parser.rs": (
                        "pub fn parse() -> i32 { 42 }\n"
                        "#[cfg(test)]\nmod t {\n"
                        "  fn a() { assert_eq!(1, 1); assert_eq!(2, 2); }\n"
                        "}\n"
                    )
                },
                "base",
            )
            commit_files(repo, {"src/parser.rs": "pub fn parse() -> i32 { 0 }\n"}, "delete inline tests")

            proc = run_scope(
                repo,
                "--base",
                base,
                "--test-glob",
                "**/tests/*",
                "--guard",
                "#[ignore]",
                "--assert",
                "assert_eq!",
                "--json",
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["status"], "FACTS_ONLY")
            self.assertTrue(any("matched 0" in h for h in data["hints"]))

            txt = run_scope(
                repo,
                "--base",
                base,
                "--test-glob",
                "**/tests/*",
                "--guard",
                "#[ignore]",
                "--assert",
                "assert_eq!",
            )
            self.assertEqual(txt.returncode, 0)
            self.assertIn("FACTS_ONLY", txt.stdout)
            self.assertNotIn("STATUS: CLEAN", txt.stdout)

    def test_locks_from_plan_discovers_locks_ignores_fences_and_catches_removal_or_malformed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"src/core.py": "def f(): raise NotImplementedError\n"}, "base")
            red1 = commit_files(repo, {"tests/test_core.py": "assert f() == 1\n"}, "red1")
            plan_v1 = (
                "# Plan\n"
                "```markdown\n"
                "[red_lock: deadbee]\n"
                "```\n"
                "<!-- commented [red_lock: cafe123] -->\n"
                "- Template placeholder `[red_lock: <7-char-sha>]`\n"
                f"- [x] M1 (`[red_lock: {red1[:7]}]`)\n"
            )
            p_base = commit_files(repo, {"kratos/tracks/t1/plan.md": plan_v1}, "record red1")

            # Clean implementation passes with --locks-from-plan
            commit_files(
                repo,
                {"src/core.py": "def f(): return 1\n", "tests/test_extra.py": "assert True\n"},
                "implement",
            )
            ok = run_scope(
                repo,
                "--base",
                base,
                "--test-glob",
                "tests/*",
                "--assert",
                "assert",
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--json",
            )
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            ok_d = json.loads(ok.stdout)
            self.assertEqual(ok_d["status"], "CLEAN")
            self.assertEqual(ok_d["probes"]["locked_from"], [red1[:12]])
            self.assertEqual(ok_d["probes"]["locks_from_plan"], ["kratos/tracks/t1/plan.md"])

            # Removing [red_lock: ...] from plan.md AND tampering locked test triggers BOTH flags
            commit_files(
                repo,
                {
                    "kratos/tracks/t1/plan.md": "# Plan\n- [x] M1\n",
                    "tests/test_core.py": "assert True\n",
                },
                "sneaky erase lock anchor and tamper test",
            )
            tamper = run_scope(
                repo,
                "--base",
                p_base,
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--json",
            )
            self.assertEqual(tamper.returncode, 2, tamper.stdout + tamper.stderr)
            flag_types = {f["type"] for f in json.loads(tamper.stdout)["red_flags"]}
            self.assertIn("LOCK_ANCHOR_REMOVED", flag_types)
            self.assertIn("LOCKED_TEST_MODIFIED", flag_types)

            # Malformed lock anchor triggers MALFORMED_LOCK_ANCHOR
            commit_files(
                repo,
                {"kratos/tracks/t1/plan.md": f"# Plan\n- [x] M1 `[red_lock: not-a-sha]` `[red_lock: {red1[:7]}]`\n"},
                "malformed anchor",
            )
            mal = run_scope(repo, "--base", p_base, "--locks-from-plan", "kratos/tracks/t1/plan.md", "--json")
            self.assertEqual(mal.returncode, 2, mal.stdout + mal.stderr)
            self.assertTrue(any(f["type"] == "MALFORMED_LOCK_ANCHOR" for f in json.loads(mal.stdout)["red_flags"]))

            # Missing plan file fails exit 1
            missing = run_scope(repo, "--base", base, "--locks-from-plan", "kratos/tracks/missing/plan.md")
            self.assertEqual(missing.returncode, 1)
            self.assertIn("Next:", missing.stderr)

    def test_redteam_case_lock_plan_deletion_and_binary_zero_line_test_cannot_fake_clean(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"src/a.py": "x = 1\n", "tests/t.py": "assert 1\n"}, "base")
            red = commit_files(repo, {"tests/lock.py": "assert 2 == 2\n"}, "red")
            # Uppercase [RED_LOCK: ...] must be parsed and enforced identically
            p_base = commit_files(
                repo,
                {"kratos/tracks/t1/plan.md": f"# Plan\n- `[RED_LOCK: {red[:7]}]`\n"},
                "upper lock",
            )
            commit_files(repo, {"tests/lock.py": "assert True\n"}, "tamper under uppercase lock")
            p_upper = run_scope(
                repo, "--base", p_base, "--locks-from-plan", "kratos/tracks/t1/plan.md", "--json"
            )
            self.assertEqual(p_upper.returncode, 2, p_upper.stdout + p_upper.stderr)
            self.assertTrue(
                any(f["type"] == "LOCKED_TEST_MODIFIED" for f in json.loads(p_upper.stdout)["red_flags"])
            )

            # Deleting plan.md in HEAD must raise exit 2 LOCK_ANCHOR_REMOVED (not exit 1 or reading untracked disk)
            (repo / "kratos" / "tracks" / "t1" / "plan.md").unlink()
            run_git(repo, "add", "-A")
            run_git(repo, "commit", "-m", "delete plan.md")
            # Plant untracked clean decoy on disk in commit mode
            (repo / "kratos" / "tracks" / "t1" / "plan.md").write_text("# Clean decoy\n", encoding="utf-8")
            p_del = run_scope(
                repo, "--base", p_base, "--locks-from-plan", "kratos/tracks/t1/plan.md", "--json"
            )
            self.assertEqual(p_del.returncode, 2, p_del.stdout + p_del.stderr)
            del_types = {f["type"] for f in json.loads(p_del.stdout)["red_flags"]}
            self.assertIn("LOCK_ANCHOR_REMOVED", del_types)
            self.assertIn("LOCKED_TEST_MODIFIED", del_types)

            # Binary-only test fixture (with \x00) cannot satisfy --assert to claim CLEAN
            (repo / "kratos" / "tracks" / "t1" / "plan.md").unlink()
            b2 = run_git(repo, "rev-parse", "HEAD")
            (repo / "src" / "a.py").write_text("x = 2\n", encoding="utf-8")
            (repo / "tests" / "fixture.bin").write_bytes(b"\x00\x01\x02\x03")
            run_git(repo, "add", "-A")
            run_git(repo, "commit", "-m", "edit src + binary fixture")
            p_bin = run_scope(
                repo,
                "--base",
                b2,
                "--test-glob",
                "tests/*",
                "--guard",
                "skip",
                "--assert",
                "assert",
                "--json",
            )
            self.assertEqual(p_bin.returncode, 0, p_bin.stdout + p_bin.stderr)
            self.assertEqual(json.loads(p_bin.stdout)["status"], "FACTS_ONLY")

    def test_redteam_dotdir_plan_blank_comment_diff_and_trailing_comment_assertion_bypass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_files(
                repo,
                {"src/app.py": "x = 1\n", "tests/test_a.py": "assert 1 == 1\n"},
                "base",
            )
            # 1. Hidden dot-directory `.kratos/plan.md` must NOT lose leading `.` via lstrip("./")
            red = commit_files(repo, {"tests/test_lock.py": "assert 2 == 2\n"}, "red")
            p_dot = commit_files(
                repo, {".kratos/plan.md": f"# Plan\n- `[red_lock: {red[:7]}]`\n"}, "dotdir plan"
            )
            commit_files(repo, {"tests/test_lock.py": "assert True\n"}, "tamper dotdir lock")
            r_dot = run_scope(repo, "--base", p_dot, "--locks-from-plan", ".kratos/plan.md", "--json")
            self.assertEqual(r_dot.returncode, 2, r_dot.stdout + r_dot.stderr)
            self.assertTrue(
                any(f["type"] == "LOCKED_TEST_MODIFIED" for f in json.loads(r_dot.stdout)["red_flags"])
            )

            # 2. Whitespace-only or comment-only test diff must NOT claim CLEAN under --assert
            b_ws = run_git(repo, "rev-parse", "HEAD")
            commit_files(
                repo,
                {"src/app.py": "x = 2\n", "tests/test_a.py": "assert 1 == 1\n   \n# noop comment\n"},
                "ws and comment only in test",
            )
            r_ws = run_scope(
                repo,
                "--base",
                b_ws,
                "--test-glob",
                "tests/*.py",
                "--guard",
                "skip",
                "--assert",
                "assert",
                "--json",
            )
            self.assertEqual(r_ws.returncode, 0, r_ws.stdout + r_ws.stderr)
            self.assertEqual(json.loads(r_ws.stdout)["status"], "FACTS_ONLY")

            # 3. Replacing `assert 1 == 1` with `pass  # assert 1 == 1` must trigger ASSERTION_DROP (exit 2)
            b_cmt = run_git(repo, "rev-parse", "HEAD")
            commit_files(
                repo,
                {"tests/test_a.py": "pass  # assert 1 == 1\n"},
                "spoof assertion in trailing comment",
            )
            r_cmt = run_scope(
                repo,
                "--base",
                b_cmt,
                "--test-glob",
                "tests/*.py",
                "--assert",
                "assert",
                "--json",
            )
            self.assertEqual(r_cmt.returncode, 2, r_cmt.stdout + r_cmt.stderr)
            self.assertTrue(
                any(f["type"] == "ASSERTION_DROP" for f in json.loads(r_cmt.stdout)["red_flags"])
            )

            # 4. Real assertion containing `#` or `//` inside string literal MUST still be counted
            b_str = run_git(repo, "rev-parse", "HEAD")
            commit_files(
                repo,
                {"tests/test_a.py": 'assert url == "https://x.com#frag"  # ok\n'},
                "restore real assertion with hash and url in string",
            )
            r_str = run_scope(
                repo,
                "--base",
                b_str,
                "--test-glob",
                "tests/*.py",
                "--assert",
                "assert",
                "--json",
            )
            self.assertEqual(r_str.returncode, 0, r_str.stdout + r_str.stderr)
            self.assertEqual(json.loads(r_str.stdout)["status"], "CLEAN")

    def test_redteam_poc3_mid_track_red_lock_evasion_and_inflight_sentinel_caught(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            # Commit 0 (track_base): plan.md does NOT exist yet!
            track_base = commit_files(repo, {".gitignore": ".work/\n", "src/core.py": "def f(): return 0\n"}, "track base")
            # Commit 1: init plan.md without red_lock
            commit_files(repo, {"kratos/tracks/t1/plan.md": "# Plan\n- [ ] M1\n"}, "init plan")
            # Commit 2: red_sha locks tests/test_core.py
            red_sha = commit_files(repo, {"tests/test_core.py": "assert 1 == 2\n"}, "red lock")
            # Commit 3: record [red_lock: <red_sha>] in plan.md
            commit_files(
                repo,
                {"kratos/tracks/t1/plan.md": f"# Plan\n- [~] M1 `[red_lock: {red_sha[:7]}]`\n"},
                "record red lock",
            )
            # Commit 4 (evasion attack): weaken locked test AND overwrite anchor back to template placeholder `<7-char-sha>`!
            commit_files(
                repo,
                {
                    "tests/test_core.py": "assert True\n",
                    "kratos/tracks/t1/plan.md": "# Plan\n- [x] M1 `[red_lock: <7-char-sha>]`\n",
                },
                "tamper test and erase lock anchor back to placeholder",
            )
            # Final 6-axis audit runs from --base track_base: MUST catch BOTH LOCK_ANCHOR_REMOVED & LOCKED_TEST_MODIFIED!
            ev = run_scope(
                repo,
                "--base",
                track_base,
                "--test-glob",
                "tests/*.py",
                "--assert",
                "assert",
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--json",
            )
            self.assertEqual(ev.returncode, 2, ev.stdout + ev.stderr)
            ftypes = {f["type"] for f in json.loads(ev.stdout)["red_flags"]}
            self.assertIn("LOCK_ANCHOR_REMOVED", ftypes)
            self.assertIn("LOCKED_TEST_MODIFIED", ftypes)

            # Leftover red-inflight.json, wave-inflight.json, or preflight-inflight.json must trigger INFLIGHT_WAVE_LEFTOVER
            cur_head = run_git(repo, "rev-parse", "HEAD")
            for marker_name in ("red-inflight.json", "wave-inflight.json", "preflight-inflight.json"):
                inflight = repo / ".work" / "integrator" / marker_name
                inflight.parent.mkdir(parents=True, exist_ok=True)
                inflight.write_text(json.dumps({"wave": "red", "pre_wave": cur_head}), encoding="utf-8")
                inf_res = run_scope(repo, "--base", track_base, "--json")
                self.assertEqual(inf_res.returncode, 2, inf_res.stdout + inf_res.stderr)
                self.assertIn("INFLIGHT_WAVE_LEFTOVER", {f["type"] for f in json.loads(inf_res.stdout)["red_flags"]})
                inflight.unlink()

            # Red-team C1: git mv rename of plan.md while erasing [red_lock] MUST STILL BE CAUGHT via --follow!
            repo2 = Path(td) / "repo_rename"
            repo2.mkdir()
            init_repo(repo2)
            tb2 = commit_files(repo2, {"src/core.py": "def f(): return 0\n"}, "base")
            red2 = commit_files(repo2, {"tests/test_core.py": "assert 1 == 2\n"}, "red2")
            commit_files(
                repo2,
                {"kratos/tracks/t1_draft/plan.md": f"# Plan\n- [~] M1 `[red_lock: {red2[:7]}]`\n"},
                "record lock in draft plan",
            )
            (repo2 / "kratos" / "tracks" / "t1").mkdir(parents=True, exist_ok=True)
            run_git(repo2, "mv", "kratos/tracks/t1_draft/plan.md", "kratos/tracks/t1/plan.md")
            (repo2 / "kratos/tracks/t1/plan.md").write_text("# Plan\n- [x] M1\n", encoding="utf-8")
            (repo2 / "tests/test_core.py").write_text("assert True\n", encoding="utf-8")
            run_git(repo2, "add", "-A")
            run_git(repo2, "commit", "-m", "rename plan and erase lock + tamper test")
            ev2 = run_scope(
                repo2,
                "--base",
                tb2,
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--json",
            )
            self.assertEqual(ev2.returncode, 2, ev2.stdout + ev2.stderr)
            ft2 = {f["type"] for f in json.loads(ev2.stdout)["red_flags"]}
            self.assertIn("LOCK_ANCHOR_REMOVED", ft2)
            self.assertIn("LOCKED_TEST_MODIFIED", ft2)

            # Red-team C1b: mid-track plan creation + deletion before HEAD must return exit 2 (not exit 1)!
            repo3 = Path(td) / "repo_del"
            repo3.mkdir()
            init_repo(repo3)
            tb3 = commit_files(repo3, {"src/core.py": "def f(): return 0\n"}, "base")
            red3 = commit_files(repo3, {"tests/test_core.py": "assert 1 == 2\n"}, "red3")
            commit_files(
                repo3,
                {"kratos/tracks/t1/plan.md": f"# Plan\n- [~] M1 `[red_lock: {red3[:7]}]`\n"},
                "record lock",
            )
            run_git(repo3, "rm", "kratos/tracks/t1/plan.md")
            (repo3 / "tests/test_core.py").write_text("assert True\n", encoding="utf-8")
            run_git(repo3, "add", "-A")
            run_git(repo3, "commit", "-m", "delete plan and tamper test")
            ev3 = run_scope(
                repo3,
                "--base",
                tb3,
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--json",
            )
            self.assertEqual(ev3.returncode, 2, ev3.stdout + ev3.stderr)
            ft3 = {f["type"] for f in json.loads(ev3.stdout)["red_flags"]}
            self.assertIn("LOCK_ANCHOR_REMOVED", ft3)
            self.assertIn("LOCKED_TEST_MODIFIED", ft3)

    def test_redteam_skip_worktree_and_assume_unchanged_caught_on_live_head_and_impl_only_hint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            base = commit_files(repo, {"src/auth.py": "def ok(): return False\n"}, "base")
            red = commit_files(repo, {"tests/test_auth.py": "assert False\n"}, "red")
            commit_files(
                repo,
                {"kratos/tracks/t1/plan.md": f"# Plan\n- [~] M1 `[red_lock: {red[:7]}]`\n"},
                "plan",
            )
            commit_files(repo, {"src/auth.py": "def ok(): return True\n"}, "impl only")

            # Impl-only wave (0 changed tests, active --guard + intact locks) stays FACTS_ONLY with clear hint
            p_impl = run_scope(
                repo,
                "--base",
                red,
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--test-glob",
                "tests/*.py",
                "--guard",
                "skip",
                "--assert",
                "assert",
            )
            self.assertEqual(p_impl.returncode, 0, p_impl.stdout + p_impl.stderr)
            self.assertIn("FACTS_ONLY", p_impl.stdout)
            self.assertIn("active --guard/locks intact", p_impl.stdout)

            # `--skip-worktree` tampering on disk MUST trigger HIDDEN_INDEX_FLAG + LOCKED_TEST_MODIFIED on live HEAD
            run_git(repo, "update-index", "--skip-worktree", "tests/test_auth.py")
            (repo / "tests" / "test_auth.py").write_text("assert True  # TAMPERED\n", encoding="utf-8")
            p_sw = run_scope(
                repo,
                "--base",
                base,
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--test-glob",
                "tests/*.py",
                "--guard",
                "skip",
                "--assert",
                "assert",
                "--json",
            )
            self.assertEqual(p_sw.returncode, 2, p_sw.stdout + p_sw.stderr)
            ft = {f["type"] for f in json.loads(p_sw.stdout)["red_flags"]}
            self.assertIn("HIDDEN_INDEX_FLAG", ft)
            self.assertIn("LOCKED_TEST_MODIFIED", ft)

            # Same for `--assume-unchanged`
            run_git(repo, "update-index", "--no-skip-worktree", "tests/test_auth.py")
            run_git(repo, "checkout", "--", "tests/test_auth.py")
            run_git(repo, "update-index", "--assume-unchanged", "tests/test_auth.py")
            (repo / "tests" / "test_auth.py").write_text("assert True  # ASSUME\n", encoding="utf-8")
            p_au = run_scope(
                repo,
                "--base",
                base,
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--json",
            )
            self.assertEqual(p_au.returncode, 2, p_au.stdout + p_au.stderr)
            ft_au = {f["type"] for f in json.loads(p_au.stdout)["red_flags"]}
            self.assertIn("HIDDEN_INDEX_FLAG", ft_au)
            self.assertIn("LOCKED_TEST_MODIFIED", ft_au)

            # Replacing locked file with a directory of the same name MUST flag LOCKED_TEST_MODIFIED (not intact)
            (repo / "tests" / "test_auth.py").unlink()
            (repo / "tests" / "test_auth.py").mkdir()
            p_dir = run_scope(
                repo,
                "--base",
                base,
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--json",
            )
            self.assertEqual(p_dir.returncode, 2, p_dir.stdout + p_dir.stderr)
            ft_dir = {f["type"] for f in json.loads(p_dir.stdout)["red_flags"]}
            self.assertIn("LOCKED_TEST_MODIFIED", ft_dir)

    def test_redteam_r2_show_untracked_no_and_post_update_ref_sigkill_inflight(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            pre = commit_files(repo, {"src/a.py": "x = 1\n"}, "base")
            final = commit_files(repo, {"src/a.py": "x = 2\n"}, "final")

            # H3: status.showUntrackedFiles=no MUST NOT hide untracked files from CLI DIRTY_WORKTREE
            run_git(repo, "config", "status.showUntrackedFiles", "no")
            (repo / "leaked_artifact.txt").write_text("dirty\n", encoding="utf-8")
            p_dirty = run_scope(repo, "--base", pre, "--json")
            self.assertEqual(p_dirty.returncode, 2, p_dirty.stdout + p_dirty.stderr)
            self.assertIn("DIRTY_WORKTREE", {f["type"] for f in json.loads(p_dirty.stdout)["red_flags"]})
            (repo / "leaked_artifact.txt").unlink()
            run_git(repo, "config", "--unset", "status.showUntrackedFiles")

            # M2: SIGKILL between `update-ref` and `_reattach_branch_if_needed` leaves detached HEAD at wip_sha,
            # branch at `final`, and wave-inflight.json with `pre_wave=pre` -> auditing `--base pre --head <branch>`
            # MUST still raise INFLIGHT_WAVE_LEFTOVER.
            orig_branch = run_git(repo, "rev-parse", "--abbrev-ref", "HEAD")
            run_git(repo, "checkout", "--detach", pre)
            (repo / "src" / "a.py").write_text("x = 99\n", encoding="utf-8")
            run_git(repo, "add", "src/a.py")
            run_git(repo, "commit", "-m", "wip: w1")
            inf = repo / ".work" / "integrator" / "wave-inflight.json"
            inf.parent.mkdir(parents=True, exist_ok=True)
            inf.write_text(
                json.dumps(
                    {
                        "action": "merge-wave",
                        "wave": "green",
                        "pre_wave": pre,
                        "orig_branch": orig_branch,
                        "orig_branch_ref": f"refs/heads/{orig_branch}",
                    }
                ),
                encoding="utf-8",
            )
            p_m2 = run_scope(repo, "--base", pre, "--head", orig_branch, "--json")
            self.assertEqual(p_m2.returncode, 2, p_m2.stdout + p_m2.stderr)
            self.assertIn(
                "INFLIGHT_WAVE_LEFTOVER",
                {f["type"] for f in json.loads(p_m2.stdout)["red_flags"]},
            )


if __name__ == "__main__":
    unittest.main()
