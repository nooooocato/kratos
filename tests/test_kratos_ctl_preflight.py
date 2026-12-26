#!/usr/bin/env python3
"""Preflight, manifest/env/BatBadBut, toolchain preservation, and test-dispute tests for `scripts/kratos_ctl.py`."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from git_fixture import (
    KRATOS_CTL_SCRIPT as SCRIPT,
    clean_git_env as _clean_env,
    commit_files,
    init_repo,
    make_shard_commit,
    run_ctl,
    run_git,
    write_manifest,
)


class KratosCtlPreflightTests(unittest.TestCase):
    def test_preflight_blocks_governance_allowlist_locked_overlap_and_mutable_branch_refs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            commit_files(
                repo,
                {
                    ".gitignore": ".work/\n",
                    "AGENTS.md": "# rules\n",
                    "src/a.py": "x = 1\n",
                    "src/shared.py": "s = 0\n",
                },
                "base",
            )
            red = commit_files(repo, {"tests/test_lock.py": "assert True\n"}, "red")
            head = commit_files(
                repo,
                {"kratos/tracks/t1/plan.md": f"# Plan\n- `[red_lock: {red[:7]}]`\n"},
                "plan",
            )

            m_mut = write_manifest(
                root, "mut.json", [{"worker": "w1", "commit": "master", "allow": ["src/a.py"]}]
            )
            p_mut = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_mut))
            self.assertEqual(p_mut.returncode, 1)
            self.assertIn("immutable", p_mut.stderr)

            bad_gov = make_shard_commit(repo, head, "b-gov", {"AGENTS.md": "hacked\n"}, "touch gov")
            bad_lock = make_shard_commit(repo, head, "b-lock", {"tests/test_lock.py": "pass\n"}, "touch lock")
            bad_out = make_shard_commit(repo, head, "b-out", {"src/sneaky.py": "1\n"}, "outside allow")
            ov1 = make_shard_commit(repo, head, "ov1", {"src/shared.py": "s = 1\n"}, "ov1")
            ov2 = make_shard_commit(repo, head, "ov2", {"src/shared.py": "s = 2\n"}, "ov2")

            m_bad = write_manifest(
                root,
                "bad.json",
                [
                    {"worker": "w-gov", "commit": bad_gov, "allow": ["AGENTS.md"]},
                    {"worker": "w-lock", "commit": bad_lock, "allow": ["tests/*"]},
                    {"worker": "w-out", "commit": bad_out, "allow": ["src/a.py"]},
                    {"worker": "w-ov1", "commit": ov1, "allow": ["src/shared.py"]},
                    {"worker": "w-ov2", "commit": ov2, "allow": ["src/shared.py"]},
                ],
            )
            p_bad = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "green",
                "--manifest",
                str(m_bad),
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--json",
            )
            self.assertEqual(p_bad.returncode, 2, p_bad.stdout + p_bad.stderr)
            codes = {v["code"] for v in json.loads(p_bad.stdout)["violations"]}
            self.assertEqual(
                codes,
                {"GOVERNANCE_FILE_TOUCHED", "LOCKED_TEST_TOUCHED", "OUT_OF_ALLOWLIST", "SHARD_PATH_OVERLAP"},
            )
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), head)

    def test_pre_wave_test_dispute_passthrough_symlink_block_and_single_star_glob_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            commit_files(
                repo,
                {
                    ".gitignore": ".work/\n",
                    "AGENTS.md": "SAFE\n",
                    "src/a.py": "def f(): return 1\n",
                    "src/deep/vault.py": "SECRET = 1\n",
                },
                "base",
            )
            old_red = commit_files(repo, {"tests/t.py": "assert 1 == 2\n"}, "old red")
            new_red = commit_files(repo, {"tests/t.py": "assert 1 == 1\n"}, "test dispute revision")
            pre_wave = commit_files(
                repo,
                {
                    "kratos/tracks/t1/plan.md": (
                        f"# Plan\n- `[red_lock: {old_red[:7]}]` `[red_lock: {new_red[:7]}]`\n"
                    )
                },
                "record both anchors",
            )
            ok_shard = make_shard_commit(repo, pre_wave, "ok-impl", {"src/a.py": "def f(): return 2\n"}, "impl")
            m_ok = write_manifest(root, "ok.json", [{"worker": "w1", "commit": ok_shard, "allow": ["src/*.py"]}])
            p_pass = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "green",
                "--manifest",
                str(m_ok),
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--test-cmd",
                f'"{sys.executable}" -B -S tests/t.py',
                "--message",
                "feat: pass after test dispute",
                "--json",
            )
            self.assertEqual(p_pass.returncode, 0, p_pass.stdout + p_pass.stderr)
            d_pass = json.loads(p_pass.stdout)
            self.assertEqual(d_pass["status"], "PASS")
            self.assertTrue(
                any(n["file"] == "tests/t.py" for n in d_pass.get("pre_wave_locked_notices", [])),
                d_pass,
            )

            cur = run_git(repo, "rev-parse", "HEAD")
            deep_shard = make_shard_commit(
                repo, cur, "deep-edit", {"src/deep/vault.py": "SECRET = 999\n"}, "deep edit"
            )
            m_star = write_manifest(
                root, "star.json", [{"worker": "w-deep", "commit": deep_shard, "allow": ["src/*.py"]}]
            )
            p_star = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_star), "--json")
            self.assertEqual(p_star.returncode, 2, p_star.stdout + p_star.stderr)
            self.assertEqual(
                {v["code"] for v in json.loads(p_star.stdout)["violations"]}, {"OUT_OF_ALLOWLIST"}
            )

            orig_branch = run_git(repo, "rev-parse", "--abbrev-ref", "HEAD")
            run_git(repo, "checkout", "-b", "sym-shard", cur)
            blob_oid = subprocess.run(
                ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
                input="../AGENTS.md",
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=_clean_env(),
                check=True,
            ).stdout.strip()
            run_git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob_oid},src/link_agents")
            run_git(repo, "commit", "-m", "add symlink")
            sym_sha = run_git(repo, "rev-parse", "HEAD")
            run_git(repo, "checkout", orig_branch)

            m_sym = write_manifest(
                root, "sym.json", [{"worker": "w-sym", "commit": sym_sha, "allow": ["src/*"]}]
            )
            p_sym = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_sym), "--json")
            self.assertEqual(p_sym.returncode, 2, p_sym.stdout + p_sym.stderr)
            self.assertEqual(
                {v["code"] for v in json.loads(p_sym.stdout)["violations"]}, {"SYMLINK_FORBIDDEN"}
            )

    def test_red_wave_preserves_gitignored_toolchains_pins_ref_and_recovers_from_sigkill_inflight(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            base = commit_files(
                repo,
                {
                    ".gitignore": ".work/\n.venv/\nweb/dist/\n",
                    "src/app.py": "def f(): raise NotImplementedError\n",
                },
                "base",
            )
            (repo / ".venv" / "Scripts").mkdir(parents=True)
            (repo / ".venv" / "Scripts" / "marker.txt").write_text("VENV_OK", encoding="utf-8")
            (repo / "web" / "dist").mkdir(parents=True)
            (repo / "web" / "dist" / "index.html").write_text("<h1>ok</h1>", encoding="utf-8")

            red_shard = make_shard_commit(
                repo,
                base,
                "red-1",
                {
                    "tests/test_app.py": (
                        "from pathlib import Path\n"
                        "assert Path('.venv/Scripts/marker.txt').is_file()\n"
                        "assert Path('web/dist/index.html').is_file()\n"
                        "import sys; sys.path.insert(0, 'src'); from app import f; assert f() == 1\n"
                    )
                },
                "red test",
            )
            alt_shard = make_shard_commit(repo, base, "red-alt", {"tests/test_other.py": "assert False\n"}, "alt")
            m = root / "red.json"
            m.write_text(
                json.dumps(
                    {
                        "shards": [{"worker": "rt", "commit": red_shard, "allow": ["tests/test_app.py"]}],
                        "lint_cmds": [
                            [
                                sys.executable,
                                "-B",
                                "-S",
                                "-c",
                                "from pathlib import Path; import sys; "
                                "sys.exit(0 if Path('.venv/Scripts/marker.txt').is_file() and Path('web/dist/index.html').is_file() else 1)",
                            ]
                        ],
                        "test_cmds": [[sys.executable, "-B", "-S", "tests/test_app.py"]],
                    }
                ),
                encoding="utf-8",
            )
            orig_branch = run_git(repo, "rev-parse", "--abbrev-ref", "HEAD")

            p1 = run_ctl(repo, "merge-wave", "--wave", "red", "--manifest", str(m), "--json")
            self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
            d1 = json.loads(p1.stdout)
            self.assertEqual(d1["status"], "AWAITING_CONFIRM")
            tok = d1["confirm_token"]
            tree_oid = tok.split(":")[0]
            self.assertEqual(run_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), orig_branch)
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), base)
            self.assertEqual(run_git(repo, "status", "--porcelain"), "")
            self.assertTrue((repo / ".venv" / "Scripts" / "marker.txt").is_file())
            self.assertTrue((repo / "web" / "dist" / "index.html").is_file())
            self.assertFalse((repo / ".work" / "integrator" / "red-inflight.json").exists())
            ref_chk = run_git(repo, "rev-parse", "--verify", f"refs/kratos/red-pending/{tree_oid[:16]}")
            self.assertTrue(len(ref_chk) == 40)

            m_tamper = write_manifest(
                root, "red_tamper.json", [{"worker": "rt", "commit": alt_shard, "allow": ["tests/test_other.py"]}]
            )
            p_tamper = run_ctl(
                repo, "merge-wave", "--wave", "red", "--manifest", str(m_tamper), "--confirm-token", tok, "--json"
            )
            self.assertEqual(p_tamper.returncode, 2, p_tamper.stdout + p_tamper.stderr)
            self.assertIn("TOKEN_MISMATCH", p_tamper.stdout)

            p2 = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m),
                "--confirm-token",
                tok,
                "--message",
                "test: lock red",
                "--json",
            )
            self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
            self.assertEqual(json.loads(p2.stdout)["status"], "PASS")
            self.assertEqual(run_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), orig_branch)
            ref_gone = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "--verify", f"refs/kratos/red-pending/{tree_oid[:16]}"],
                capture_output=True,
                text=True,
                env=_clean_env(),
            )
            self.assertNotEqual(ref_gone.returncode, 0)

            pre_crash = run_git(repo, "rev-parse", "HEAD")
            run_git(repo, "checkout", "--detach", pre_crash)
            commit_files(repo, {"tests/unverified.py": "assert False\n"}, "wip: crashed-red")
            self.assertEqual(run_git(repo, "rev-parse", orig_branch), pre_crash)
            inflight = repo / ".work" / "integrator" / "red-inflight.json"
            inflight.parent.mkdir(parents=True, exist_ok=True)
            inflight.write_text(
                json.dumps({"wave": "red", "pre_wave": pre_crash, "orig_branch": orig_branch, "pid": 999999}),
                encoding="utf-8",
            )
            self.assertEqual(run_git(repo, "status", "--porcelain"), "")
            p_blk = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_tamper), "--json")
            self.assertEqual(p_blk.returncode, 2, p_blk.stdout + p_blk.stderr)
            self.assertEqual(json.loads(p_blk.stdout)["status"], "BLOCKED")
            self.assertIn("red-inflight.json", p_blk.stdout)

            p_bad_rec = run_ctl(repo, "rollback-wave", "--pre-wave", "HEAD")
            self.assertEqual(p_bad_rec.returncode, 1)
            self.assertEqual(run_git(repo, "rev-parse", orig_branch), pre_crash)

            p_rec = run_ctl(repo, "rollback-wave", "--pre-wave", pre_crash, "--json")
            self.assertEqual(p_rec.returncode, 0, p_rec.stdout + p_rec.stderr)
            self.assertEqual(run_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), orig_branch)
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre_crash)
            self.assertFalse(inflight.exists())
            self.assertFalse((repo / "tests" / "unverified.py").exists())

    def test_manifest_commands_env_unset_cli_mix_reject_and_pending_red_lock_bounce_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            base = commit_files(
                repo,
                {
                    ".gitignore": ".work/\n",
                    "src/a.py": "x = 1\n",
                    "kratos/tracks/t1/plan.md": "# Plan\n- [ ] M1 `[red_lock: pending]`\n",
                },
                "base",
            )
            shard = make_shard_commit(repo, base, "s1", {"src/a.py": "x = 2\n"}, "edit")

            m_plain = write_manifest(root, "plain.json", [{"worker": "w1", "commit": shard, "allow": ["src/a.py"]}])
            p_pend = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "skeleton",
                "--manifest",
                str(m_plain),
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--json",
            )
            self.assertEqual(p_pend.returncode, 2, p_pend.stdout + p_pend.stderr)
            d_pend = json.loads(p_pend.stdout)
            self.assertEqual(d_pend["status"], "BOUNCE")
            self.assertEqual(d_pend["violations"][0]["code"], "MALFORMED_LOCK_ANCHOR")

            head_clean = commit_files(repo, {"kratos/tracks/t1/plan.md": "# Plan\n- [ ] M1\n"}, "clean plan")
            shard2 = make_shard_commit(repo, head_clean, "s2", {"src/a.py": "x = 3\n"}, "edit2")
            m_env = root / "env.json"
            m_env.write_text(
                json.dumps(
                    {
                        "shards": [{"worker": "w1", "commit": shard2, "allow": ["src/a.py"]}],
                        "lint_cmds": [
                            f'"{sys.executable}" -B -S -c "import os; assert os.environ.get(\'KRATOS_TEST_FLAG\') == \'yes\'"'
                        ],
                        "test_cmds": [
                            [
                                sys.executable,
                                "-B",
                                "-S",
                                "-c",
                                "import os; assert 'KRATOS_UNSET_VAR' not in os.environ; s = \"a'b\"; assert s == \"a'b\"",
                            ]
                        ],
                        "env": {"KRATOS_TEST_FLAG": "yes", "KRATOS_UNSET_VAR": None},
                    }
                ),
                encoding="utf-8",
            )
            p_mix = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "green",
                "--manifest",
                str(m_env),
                "--lint-cmd",
                "echo hi",
            )
            self.assertEqual(p_mix.returncode, 1)
            self.assertIn("cannot combine", p_mix.stderr)

            env_with_var = dict(os.environ, KRATOS_UNSET_VAR="should_be_removed")
            p_ok = subprocess.run(
                [sys.executable, "-B", str(SCRIPT), "merge-wave", "--wave", "green", "--manifest", str(m_env), "--repo", str(repo), "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env_with_var,
                check=False,
            )
            self.assertEqual(p_ok.returncode, 0, p_ok.stdout + p_ok.stderr)
            self.assertEqual(json.loads(p_ok.stdout)["status"], "PASS")

            if os.name == "nt":
                cur = run_git(repo, "rev-parse", "HEAD")
                shard3 = make_shard_commit(repo, cur, "s3", {"src/a.py": "x = 4\n"}, "edit3")
                bat = root / "tool.cmd"
                bat.write_text("@echo off\necho %*\n", encoding="utf-8")
                for bad_exe in (str(bat), str(bat) + " ", str(bat) + "."):
                    m_bat = root / "bat.json"
                    m_bat.write_text(
                        json.dumps(
                            {
                                "shards": [{"worker": "w1", "commit": shard3, "allow": ["src/a.py"]}],
                                "lint_cmds": [[bad_exe, "a&calc"]],
                            }
                        ),
                        encoding="utf-8",
                    )
                    p_bat = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_bat))
                    self.assertEqual(p_bat.returncode, 1, bad_exe)
                    self.assertEqual(run_git(repo, "rev-parse", "HEAD"), cur)
                    self.assertEqual(run_git(repo, "status", "--porcelain"), "")

    def test_preflight_streaming_green_red_locks_no_gitignore_and_sigkill_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            commit_files(
                repo,
                {
                    "kratos/tracks/t1/plan.md": "# Plan\n- [ ] M1\n",
                    "src/a.py": "def fa(): raise NotImplementedError\n",
                    "src/b.py": "def fb(): raise NotImplementedError\n",
                },
                "base",
            )
            red_sha = commit_files(
                repo,
                {"tests/test_a.py": "import sys; sys.path.insert(0, '.')\nfrom src.a import fa\nassert fa() == 42\n"},
                "test(red): lock a",
            )
            pre = commit_files(
                repo,
                {"kratos/tracks/t1/plan.md": f"# Plan\n- [~] M1 `[red_lock: {red_sha[:7]}]`\n"},
                "record red_lock",
            )
            orig_branch = run_git(repo, "rev-parse", "--abbrev-ref", "HEAD")

            s_other_red = make_shard_commit(repo, pre, "r_other", {"tests/test_b.py": "assert False\n"}, "red b")
            s_a = make_shard_commit(repo, pre, "coder-a", {"src/a.py": "def fa(): return 42\n"}, "impl a")
            s_tamper = make_shard_commit(
                repo, pre, "tamper", {"tests/test_a.py": "assert True\n"}, "tamper lock"
            )

            m_r = write_manifest(
                root, "m_r.json", [{"worker": "rt-b", "commit": s_other_red, "allow": ["tests/test_b.py"]}]
            )
            p_r1 = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m_r),
                "--test-cmd",
                f'"{sys.executable}" -B -S -c "import sys; sys.exit(1)"',
                "--json",
            )
            self.assertEqual(p_r1.returncode, 0, p_r1.stdout + p_r1.stderr)
            pending_before = run_git(repo, "for-each-ref", "--format=%(refname)", "refs/kratos/red-pending/")
            self.assertTrue(pending_before)

            m_pf = write_manifest(root, "m_pf.json", [{"worker": "coder-a", "commit": s_a, "allow": ["src/a.py"]}])
            p_pf = run_ctl(
                repo,
                "preflight",
                "--wave",
                "green",
                "--manifest",
                str(m_pf),
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--lint-cmd",
                f'"{sys.executable}" -B -S -c "import ast; ast.parse(open(\'src/a.py\').read())"',
                "--test-cmd",
                f'"{sys.executable}" -B -S tests/test_a.py',
                "--json",
            )
            self.assertEqual(p_pf.returncode, 0, p_pf.stdout + p_pf.stderr)
            d_pf = json.loads(p_pf.stdout)
            self.assertEqual(d_pf["status"], "PREFLIGHT_PASS")
            self.assertEqual(d_pf["head_unchanged"], pre[:12])
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)
            self.assertEqual(run_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), orig_branch)
            self.assertFalse((repo / ".work" / "integrator" / "preflight-inflight.json").exists())
            self.assertEqual(
                run_git(repo, "for-each-ref", "--format=%(refname)", "refs/kratos/red-pending/"),
                pending_before,
            )

            cmd_f1 = f'"{sys.executable}" -B -S -c "import sys; sys.exit(1)"'
            cmd_f2 = f'"{sys.executable}" -B -S -c "import sys; sys.exit(2)"'
            p_pf_fail = run_ctl(
                repo,
                "preflight",
                "--wave",
                "green",
                "--manifest",
                str(m_pf),
                "--lint-cmd",
                cmd_f1,
                "--lint-cmd",
                cmd_f2,
                "--test-cmd",
                f'"{sys.executable}" -B -S -c "print(1)"',
                "--json",
            )
            self.assertEqual(p_pf_fail.returncode, 2, p_pf_fail.stdout + p_pf_fail.stderr)
            d_pff = json.loads(p_pf_fail.stdout)
            self.assertEqual(len(d_pff["checks"]), 2)
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)

            m_tamp = write_manifest(
                root, "m_tamp.json", [{"worker": "bad", "commit": s_tamper, "allow": ["tests/test_a.py"]}]
            )
            p_tamp = run_ctl(
                repo,
                "preflight",
                "--wave",
                "green",
                "--manifest",
                str(m_tamp),
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--json",
            )
            self.assertEqual(p_tamp.returncode, 2)
            self.assertEqual(json.loads(p_tamp.stdout)["violations"][0]["code"], "LOCKED_TEST_TOUCHED")

            p_pfr = run_ctl(
                repo,
                "preflight",
                "--wave",
                "red",
                "--manifest",
                str(m_r),
                "--test-cmd",
                f'"{sys.executable}" -B -S -c "import sys; sys.exit(1)"',
                "--json",
            )
            self.assertEqual(p_pfr.returncode, 0, p_pfr.stdout + p_pfr.stderr)
            d_pfr = json.loads(p_pfr.stdout)
            self.assertEqual(d_pfr["status"], "PREFLIGHT_PASS")
            self.assertNotIn("confirm_token", d_pfr)

            p_pfr0 = run_ctl(
                repo,
                "preflight",
                "--wave",
                "red",
                "--manifest",
                str(m_r),
                "--test-cmd",
                f'"{sys.executable}" -B -S -c "import sys; sys.exit(0)"',
                "--json",
            )
            self.assertEqual(p_pfr0.returncode, 2)

            run_git(repo, "checkout", "--detach", pre)
            pf_inf = repo / ".work" / "integrator" / "preflight-inflight.json"
            pf_inf.parent.mkdir(parents=True, exist_ok=True)
            pf_inf.write_text(
                json.dumps({"action": "preflight", "wave": "green", "pre_wave": pre, "orig_branch": orig_branch}),
                encoding="utf-8",
            )
            p_blk1 = run_ctl(repo, "preflight", "--wave", "green", "--manifest", str(m_pf), "--json")
            self.assertEqual(p_blk1.returncode, 2)
            self.assertIn("preflight-inflight.json", p_blk1.stdout)
            p_blk2 = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_pf), "--json")
            self.assertEqual(p_blk2.returncode, 2)
            self.assertIn("preflight-inflight.json", p_blk2.stdout)

            p_rec = run_ctl(repo, "rollback-wave", "--pre-wave", pre, "--json")
            self.assertEqual(p_rec.returncode, 0, p_rec.stdout + p_rec.stderr)
            self.assertFalse(pf_inf.exists())
            self.assertEqual(run_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), orig_branch)
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)


if __name__ == "__main__":
    unittest.main()
