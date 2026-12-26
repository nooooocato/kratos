#!/usr/bin/env python3
"""Plan-lock & red-team regression tests for Kratos verify_scope.py `--locks-from-plan`."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from git_fixture import commit_files, init_repo, run_git, run_scope


class PlanLocksVerifyScopeTests(unittest.TestCase):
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
            commit_files(repo, {"src/a.py": "x = 1\n", "tests/t.py": "assert 1\n"}, "base")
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

    def test_redteam_poc3_mid_track_red_lock_evasion_and_inflight_sentinels(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            track_base = commit_files(repo, {".gitignore": ".work/\n", "src/core.py": "def f(): return 0\n"}, "track base")
            commit_files(repo, {"kratos/tracks/t1/plan.md": "# Plan\n- [ ] M1\n"}, "init plan")
            red_sha = commit_files(repo, {"tests/test_core.py": "assert 1 == 2\n"}, "red lock")
            commit_files(
                repo,
                {"kratos/tracks/t1/plan.md": f"# Plan\n- [~] M1 `[red_lock: {red_sha[:7]}]`\n"},
                "record red lock",
            )
            commit_files(
                repo,
                {
                    "tests/test_core.py": "assert True\n",
                    "kratos/tracks/t1/plan.md": "# Plan\n- [x] M1 `[red_lock: <7-char-sha>]`\n",
                },
                "tamper test and erase lock anchor back to placeholder",
            )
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

            cur_head = run_git(repo, "rev-parse", "HEAD")
            for marker_name in ("red-inflight.json", "wave-inflight.json", "preflight-inflight.json"):
                inflight = repo / ".work" / "integrator" / marker_name
                inflight.parent.mkdir(parents=True, exist_ok=True)
                inflight.write_text(json.dumps({"wave": "red", "pre_wave": cur_head}), encoding="utf-8")
                inf_res = run_scope(repo, "--base", track_base, "--json")
                self.assertEqual(inf_res.returncode, 2, inf_res.stdout + inf_res.stderr)
                self.assertIn("INFLIGHT_WAVE_LEFTOVER", {f["type"] for f in json.loads(inf_res.stdout)["red_flags"]})
                inflight.unlink()

    def test_redteam_poc3_plan_rename_follow_catches_erased_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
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
            (repo2 / "kratos" / "tracks" / "t1" / "plan.md").write_text("# Plan\n- [x] M1\n", encoding="utf-8")
            (repo2 / "tests" / "test_core.py").write_text("assert True\n", encoding="utf-8")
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

    def test_redteam_poc3_mid_track_plan_deletion_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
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
            (repo3 / "tests" / "test_core.py").write_text("assert True\n", encoding="utf-8")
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
            commit_files(repo, {"src/a.py": "x = 2\n"}, "final")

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
