#!/usr/bin/env python3
"""Core wave lifecycle, rollback, conflict, timeout, and lint collection tests for `scripts/kratos_ctl.py`."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

from git_fixture import commit_files, init_repo, make_shard_commit, run_ctl, run_git, write_manifest


class KratosCtlWaveTests(unittest.TestCase):
    def test_full_skeleton_red_two_step_token_and_green_wave_flow(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            base = commit_files(
                repo,
                {
                    ".gitignore": ".work/\n__pycache__/\n",
                    "kratos/tracks/t1/plan.md": "# Plan\n- [ ] M1\n",
                    "src/pkg.py": "",
                },
                "init",
            )

            # 1. SKELETON_WAVE pre-places shared registration slots
            skel_sha = make_shard_commit(
                repo,
                base,
                "shard-skel",
                {
                    "src/pkg.py": "from a import fa\nfrom b import fb\n",
                    "src/a.py": "def fa(): raise NotImplementedError\n",
                    "src/b.py": "def fb(): raise NotImplementedError\n",
                },
                "skeleton slots",
            )
            m_skel = write_manifest(
                root, "skel.json", [{"worker": "skel", "commit": skel_sha, "allow": ["src/*.py"]}]
            )
            p_skel = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "skeleton",
                "--manifest",
                str(m_skel),
                "--lint-cmd",
                f'"{sys.executable}" -B -S -m py_compile src/pkg.py src/a.py src/b.py',
                "--message",
                "chore: skeleton wave",
                "--json",
            )
            self.assertEqual(p_skel.returncode, 0, p_skel.stdout + p_skel.stderr)
            d_skel = json.loads(p_skel.stdout)
            self.assertEqual(d_skel["status"], "PASS")
            head_after_skel = run_git(repo, "rev-parse", "HEAD")

            # 2. RED_WAVE Run 1 (isolated worktree -> main HEAD untouched, returns CONFIRM_TOKEN)
            red_a = make_shard_commit(
                repo,
                head_after_skel,
                "red-a",
                {"tests/test_a.py": "import sys; sys.path.insert(0, 'src'); from a import fa; assert fa() == 1\n"},
                "red a",
            )
            red_b = make_shard_commit(
                repo,
                head_after_skel,
                "red-b",
                {"tests/test_b.py": "import sys; sys.path.insert(0, 'src'); from b import fb; assert fb() == 2\n"},
                "red b",
            )
            m_red = write_manifest(
                root,
                "red.json",
                [
                    {"worker": "red-a", "commit": red_a, "allow": ["tests/test_a.py"]},
                    {"worker": "red-b", "commit": red_b, "allow": ["tests/test_b.py"]},
                ],
            )
            p_red1 = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m_red),
                "--lint-cmd",
                f'"{sys.executable}" -B -S -m py_compile tests/test_a.py tests/test_b.py',
                "--test-cmd",
                f'"{sys.executable}" -B -S tests/test_a.py',
                "--test-cmd",
                f'"{sys.executable}" -B -S tests/test_b.py',
                "--json",
            )
            self.assertEqual(p_red1.returncode, 0, p_red1.stdout + p_red1.stderr)
            d_red1 = json.loads(p_red1.stdout)
            self.assertEqual(d_red1["status"], "AWAITING_CONFIRM")
            token = d_red1["confirm_token"]
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), head_after_skel)
            self.assertEqual(run_git(repo, "status", "--porcelain"), "")

            # Red-team: forged/mismatched token rejected with exit 2
            p_bad_tok = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m_red),
                "--confirm-token",
                "0" * 40 + ":1234567890abcdef",
                "--json",
            )
            self.assertEqual(p_bad_tok.returncode, 2)
            self.assertIn("TOKEN_MISMATCH", p_bad_tok.stdout)

            # 3. RED_WAVE Run 2 with valid token atomically commits single non-merge <red_sha>
            p_red2 = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m_red),
                "--confirm-token",
                token,
                "--message",
                "test: lock red wave",
                "--json",
            )
            self.assertEqual(p_red2.returncode, 0, p_red2.stdout + p_red2.stderr)
            d_red2 = json.loads(p_red2.stdout)
            self.assertEqual(d_red2["status"], "PASS")
            red_sha = d_red2["commit_full"]
            parents = run_git(repo, "rev-list", "--parents", "-n", "1", red_sha).split()
            self.assertEqual(len(parents), 2)

            head_locked = commit_files(
                repo,
                {"kratos/tracks/t1/plan.md": f"# Plan\n- [~] M1 `[red_lock: {red_sha[:7]}]`\n"},
                "chore(kratos): record red lock",
            )

            # 4. GREEN_WAVE passes and squashes to 1 commit
            g_a = make_shard_commit(repo, head_locked, "coder-a", {"src/a.py": "def fa(): return 1\n"}, "impl a")
            g_b = make_shard_commit(repo, head_locked, "coder-b", {"src/b.py": "def fb(): return 2\n"}, "impl b")
            m_green = write_manifest(
                root,
                "green.json",
                [
                    {"worker": "coder-a", "commit": g_a, "allow": ["src/a.py"]},
                    {"worker": "coder-b", "commit": g_b, "allow": ["src/b.py"]},
                ],
            )
            p_green = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "green",
                "--manifest",
                str(m_green),
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--test-cmd",
                f'"{sys.executable}" -B -S tests/test_a.py',
                "--test-cmd",
                f'"{sys.executable}" -B -S tests/test_b.py',
                "--message",
                "feat: green wave",
                "--json",
            )
            self.assertEqual(p_green.returncode, 0, p_green.stdout + p_green.stderr)
            d_green = json.loads(p_green.stdout)
            self.assertEqual(d_green["status"], "PASS")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD~1"), head_locked)

    def test_green_wave_failure_rolls_back_cleanly_and_rollback_wave_supports_rerun_and_squash_msg(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            base = commit_files(
                repo,
                {
                    ".gitignore": ".work/\n",
                    "src/a.py": "def ok(): return False\n",
                    "tests/test_a.py": "import sys; sys.path.insert(0, 'src'); from a import ok; assert ok()\n",
                },
                "base with broken baseline",
            )
            sentinel = repo / ".work" / "keep.txt"
            sentinel.parent.mkdir(parents=True, exist_ok=True)
            sentinel.write_text("preserve me\n", encoding="utf-8")

            c_fail = make_shard_commit(repo, base, "c-fail", {"src/b.py": "y = 1\n"}, "add b")
            m_fail = write_manifest(
                root, "fail.json", [{"worker": "w-b", "commit": c_fail, "allow": ["src/b.py"]}]
            )
            p_bounce = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "green",
                "--manifest",
                str(m_fail),
                "--test-cmd",
                f'"{sys.executable}" -B -S tests/test_a.py',
                "--json",
            )
            self.assertEqual(p_bounce.returncode, 2, p_bounce.stdout + p_bounce.stderr)
            self.assertEqual(json.loads(p_bounce.stdout)["status"], "BOUNCE")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), base)
            self.assertFalse((repo / "src" / "b.py").exists())
            self.assertTrue(sentinel.exists())

            squash_msg = Path(run_git(repo, "rev-parse", "--git-path", "SQUASH_MSG"))
            if not squash_msg.is_absolute():
                squash_msg = repo / squash_msg
            squash_msg.write_text("leftover squash\n", encoding="utf-8")
            (repo / "junk.tmp").write_text("trash\n", encoding="utf-8")

            p_rb = run_ctl(
                repo,
                "rollback-wave",
                "--pre-wave",
                base,
                "--rerun-cmd",
                f'"{sys.executable}" -B -S tests/test_a.py',
                "--json",
            )
            self.assertEqual(p_rb.returncode, 0, p_rb.stdout + p_rb.stderr)
            d_rb = json.loads(p_rb.stdout)
            self.assertTrue(d_rb["squash_msg_removed"])
            self.assertFalse(squash_msg.exists())
            self.assertFalse((repo / "junk.tmp").exists())
            self.assertTrue(sentinel.exists())
            self.assertEqual(d_rb["pre_wave_check"]["result"], "FAIL")

    def test_red_wave_rejects_unexpected_green_or_lint_failure_without_moving_head(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            base = commit_files(repo, {".gitignore": ".work/\n", "src/a.py": "x = 1\n"}, "base")
            green_test = make_shard_commit(repo, base, "bad-red", {"tests/t.py": "assert 1 == 1\n"}, "already green")
            m = write_manifest(root, "m.json", [{"worker": "rt", "commit": green_test, "allow": ["tests/t.py"]}])
            p = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m),
                "--test-cmd",
                f'"{sys.executable}" -B -S tests/t.py',
                "--json",
            )
            self.assertEqual(p.returncode, 2)
            self.assertEqual(json.loads(p.stdout)["status"], "BOUNCE")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), base)

            bad_lint = make_shard_commit(repo, base, "bad-lint", {"tests/t2.py": "def broken(:\n"}, "syntax err")
            m2 = write_manifest(root, "m2.json", [{"worker": "rt", "commit": bad_lint, "allow": ["tests/t2.py"]}])
            p2 = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m2),
                "--lint-cmd",
                f'"{sys.executable}" -B -S -m py_compile tests/t2.py',
                "--test-cmd",
                f'"{sys.executable}" -B -S tests/t2.py',
                "--json",
            )
            self.assertEqual(p2.returncode, 2)
            self.assertEqual(json.loads(p2.stdout)["status"], "BOUNCE")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), base)

    def test_merge_conflict_auto_rolls_back_and_timeout_kills_process_tree(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            base = commit_files(repo, {".gitignore": ".work/\n", "src/a.py": "x = 1\n"}, "base")
            stale_shard = make_shard_commit(repo, base, "stale", {"src/a.py": "x = 100\n"}, "shard edit")
            head = commit_files(repo, {"src/a.py": "x = 200\n"}, "main edit")

            m_conf = write_manifest(
                root, "conf.json", [{"worker": "w1", "commit": stale_shard, "allow": ["src/a.py"]}]
            )
            p_conf = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "green",
                "--manifest",
                str(m_conf),
                "--json",
            )
            self.assertEqual(p_conf.returncode, 2, p_conf.stdout + p_conf.stderr)
            d_conf = json.loads(p_conf.stdout)
            self.assertEqual(d_conf["status"], "CONFLICT")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), head)
            self.assertEqual(run_git(repo, "status", "--porcelain"), "")

            ok_shard = make_shard_commit(repo, head, "ok", {"src/b.py": "y = 1\n"}, "ok edit")
            m_to = write_manifest(root, "to.json", [{"worker": "w2", "commit": ok_shard, "allow": ["src/b.py"]}])
            p_to = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "green",
                "--manifest",
                str(m_to),
                "--test-cmd",
                f'"{sys.executable}" -B -S -c "import time; time.sleep(30)"',
                "--timeout",
                "2",
                "--json",
            )
            self.assertEqual(p_to.returncode, 2, p_to.stdout + p_to.stderr)
            self.assertEqual(json.loads(p_to.stdout)["status"], "BOUNCE")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), head)
            self.assertFalse((repo / "src" / "b.py").exists())

    def test_render_summary_never_hides_failing_fifth_or_later_check(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            base = commit_files(repo, {".gitignore": ".work/\n", "src/a.py": "x = 1\n"}, "base")
            shard = make_shard_commit(repo, base, "s1", {"src/a.py": "x = 2\n"}, "edit")
            m = root / "m.json"
            ok_cmd = [sys.executable, "-B", "-S", "-c", "print('ok')"]
            fail_cmd = [sys.executable, "-B", "-S", "-c", "import sys; print('BOOM_CHECK_6'); sys.exit(1)"]
            m.write_text(
                json.dumps(
                    {
                        "shards": [{"worker": "w1", "commit": shard, "allow": ["src/a.py"]}],
                        "lint_cmds": [ok_cmd, ok_cmd, ok_cmd, ok_cmd, ok_cmd],
                        "test_cmds": [fail_cmd],
                    }
                ),
                encoding="utf-8",
            )
            p = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m))
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertIn("CHECK [FAIL exit=1]", p.stdout)
            self.assertIn("BOOM_CHECK_6", p.stdout)
            self.assertIn("CHECKS_OMITTED: 3 additional passing check(s)", p.stdout)

    def test_merge_wave_collect_all_lint_reports_all_failures_and_skips_tests(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            pre = commit_files(repo, {".gitignore": ".work/\n", "src/a.py": "x = 1\n"}, "base")
            s1 = make_shard_commit(repo, pre, "s1", {"src/a.py": "x = 2\n"}, "s1")
            test_marker = root / "test_ran.txt"

            cmd_fail1 = f'"{sys.executable}" -B -S -c "import sys; print(\'LINT_ERR_1\'); sys.exit(1)"'
            cmd_ok2 = f'"{sys.executable}" -B -S -c "print(\'LINT_OK_2\')"'
            cmd_fail3 = f'"{sys.executable}" -B -S -c "import sys; print(\'LINT_ERR_3\'); sys.exit(1)"'
            cmd_test = (
                f'"{sys.executable}" -B -S -c '
                f'"import pathlib; pathlib.Path(r\'{test_marker}\').write_text(\'ran\')"'
            )

            m_all = root / "m_all.json"
            m_all.write_text(
                json.dumps(
                    {
                        "shards": [{"worker": "w1", "commit": s1, "allow": ["src/a.py"]}],
                        "collect_all_lint": True,
                        "lint_cmds": [cmd_fail1, cmd_ok2, cmd_fail3],
                        "test_cmds": [cmd_test],
                    }
                ),
                encoding="utf-8",
            )
            p_all = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_all), "--json")
            self.assertEqual(p_all.returncode, 2, p_all.stdout + p_all.stderr)
            d_all = json.loads(p_all.stdout)
            self.assertEqual(d_all["status"], "BOUNCE")
            self.assertEqual(len(d_all["checks"]), 3)
            self.assertEqual([c["passed"] for c in d_all["checks"]], [False, True, False])
            self.assertFalse(test_marker.exists(), "test_cmds must be skipped when lint_cmds fails")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)

            s_red = make_shard_commit(repo, pre, "sred", {"tests/test_r.py": "assert False\n"}, "red")
            m_red = write_manifest(root, "m_red.json", [{"worker": "rt", "commit": s_red, "allow": ["tests/test_r.py"]}])
            p_red = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m_red),
                "--collect-all-lint",
                "--lint-cmd",
                cmd_fail1,
                "--lint-cmd",
                cmd_fail3,
                "--test-cmd",
                cmd_test,
                "--json",
            )
            self.assertEqual(p_red.returncode, 2, p_red.stdout + p_red.stderr)
            d_red = json.loads(p_red.stdout)
            self.assertNotIn("confirm_token", d_red)
            self.assertEqual(len(d_red["checks"]), 2)
            self.assertFalse(test_marker.exists())
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)

            m_bad = root / "m_bad.json"
            m_bad.write_text(
                json.dumps(
                    {
                        "shards": [{"worker": "w1", "commit": s1, "allow": ["src/a.py"]}],
                        "collect_all_lint": "true",
                    }
                ),
                encoding="utf-8",
            )
            p_bad = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_bad))
            self.assertEqual(p_bad.returncode, 1)


if __name__ == "__main__":
    unittest.main()
