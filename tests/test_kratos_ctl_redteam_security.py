#!/usr/bin/env python3
"""Red-team security regression tests (token forgery, governance, skip-worktree, submodules, tags) for `scripts/kratos_ctl.py`."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

from git_fixture import (
    commit_files,
    init_repo,
    make_shard_commit,
    run_ctl,
    run_git,
    write_manifest,
)


class KratosCtlRedteamSecurityTests(unittest.TestCase):
    def test_redteam_token_forgery_rename_bypass_case_gov_bare_allow_and_staged_work(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            base = commit_files(
                repo,
                {
                    ".gitignore": ".work/\n",
                    "AGENTS.md": "SAFE\n",
                    "src/draft.md": "line1\nline2\nline3\n",
                    "secret/deep/config.json": "{}\n",
                },
                "base",
            )

            # 1. Forged CONFIRM_TOKEN using real shard tree OID + fake log hash without Run 1 receipt
            fake_red = make_shard_commit(repo, base, "fake-red", {"tests/t.py": "assert 1 == 1\n"}, "green")
            m_fake = write_manifest(root, "fake.json", [{"worker": "rt", "commit": fake_red, "allow": ["tests/t.py"]}])
            fake_tree = run_git(repo, "rev-parse", f"{fake_red}^{{tree}}")
            p_forge = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m_fake),
                "--confirm-token",
                f"{fake_tree}:0000000000000000",
                "--json",
            )
            self.assertEqual(p_forge.returncode, 2, p_forge.stdout + p_forge.stderr)
            self.assertIn("TOKEN_MISMATCH", p_forge.stdout)
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), base)

            # 2. Case-variant governance file (`agents.md`) & bare-filename allowlist cross-dir escape
            c_case = make_shard_commit(repo, base, "c-case", {"agents.md": "pwn\n"}, "lower agents")
            c_deep = make_shard_commit(repo, base, "c-deep", {"secret/deep/config.json": '{"pwn":1}\n'}, "deep cfg")
            m_esc = write_manifest(
                root,
                "esc.json",
                [
                    {"worker": "w-case", "commit": c_case, "allow": ["agents.md"]},
                    {"worker": "w-deep", "commit": c_deep, "allow": ["config.json"]},
                ],
            )
            p_esc = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_esc), "--json")
            self.assertEqual(p_esc.returncode, 2, p_esc.stdout + p_esc.stderr)
            codes = {v["code"] for v in json.loads(p_esc.stdout)["violations"]}
            self.assertEqual(codes, {"GOVERNANCE_FILE_TOUCHED", "OUT_OF_ALLOWLIST"})

            # 3. Early-fork edit + main git mv into AGENTS.md must NOT slip past merge/post-merge audit
            early_edit = make_shard_commit(
                repo, base, "early", {"src/draft.md": "PWNED\nline2\nline3\n"}, "edit draft"
            )
            run_git(repo, "mv", "-f", "src/draft.md", "AGENTS.md")
            run_git(repo, "commit", "-m", "rename draft to AGENTS.md")
            head_mv = run_git(repo, "rev-parse", "HEAD")
            m_mv = write_manifest(
                root, "mv.json", [{"worker": "w-early", "commit": early_edit, "allow": ["src/draft.md"]}]
            )
            p_mv = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_mv), "--json")
            self.assertEqual(p_mv.returncode, 2, p_mv.stdout + p_mv.stderr)
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), head_mv)
            self.assertNotIn("PWNED", (repo / "AGENTS.md").read_text(encoding="utf-8"))

            # 4. Pre-staged `.work/` rename must be detected as dirty (BLOCKED)
            seed = repo / ".work" / "seed"
            seed.parent.mkdir(parents=True, exist_ok=True)
            seed.write_text("seed\n", encoding="utf-8")
            run_git(repo, "add", "-f", ".work/seed")
            run_git(repo, "commit", "-m", "track seed")
            run_git(repo, "mv", ".work/seed", "BACKLOG.md")
            p_dirty = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_mv), "--json")
            self.assertEqual(p_dirty.returncode, 2, p_dirty.stdout + p_dirty.stderr)
            self.assertEqual(json.loads(p_dirty.stdout)["status"], "BLOCKED")

    def test_redteam_nested_git_clean_spawn_fail_gov_glob_skip_worktree_and_pending_ref_prune(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            commit_files(
                repo,
                {
                    "src/auth.py": "def ok(): return False\n",
                    "tests/test_auth.py": "import src.auth as a\nassert a.ok()\n",
                },
                "base",
            )
            red_lock = commit_files(
                repo,
                {"tests/test_auth.py": "import src.auth as a\nassert a.ok() is True\n"},
                "red lock",
            )
            pre = commit_files(
                repo,
                {"kratos/tracks/t1/plan.md": f"# Plan\n- [~] M1 `[red_lock: {red_lock[:7]}]`\n"},
                "record lock",
            )

            # 1. Nested `.git` created by failing RED_WAVE test MUST be cleaned by `-ffd` (no permanent deadlock)
            s_nest = make_shard_commit(repo, pre, "nest", {"tests/test_new.py": "assert False\n"}, "red new")
            m_nest = write_manifest(root, "nest.json", [{"worker": "rt", "commit": s_nest, "allow": ["tests/test_new.py"]}])
            nested_cmd = (
                f'"{sys.executable}" -B -S -c '
                '"import subprocess, pathlib, sys; d = pathlib.Path(\'tmp_nested_fixture\'); d.mkdir(); '
                'subprocess.run([\'git\', \'init\', str(d)], check=True); sys.exit(1)"'
            )
            p_nest = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m_nest),
                "--test-cmd",
                nested_cmd,
                "--json",
            )
            self.assertEqual(p_nest.returncode, 0, p_nest.stdout + p_nest.stderr)
            self.assertFalse((repo / "tmp_nested_fixture").exists())
            self.assertFalse((repo / ".work" / "integrator" / "red-inflight.json").exists())
            self.assertEqual(run_ctl(repo, "rollback-wave", "--pre-wave", pre, "--json").returncode, 0)

            # 2. Non-existent executable (rc=127 spawn_failed) MUST BOUNCE RED_WAVE & leave 0 pending refs
            m_spawn = root / "spawn.json"
            m_spawn.write_text(
                json.dumps(
                    {
                        "shards": [{"worker": "rt", "commit": s_nest, "allow": ["tests/test_new.py"]}],
                        "test_cmds": [["nonexistent_kratos_runner_xyz_999", "--run"]],
                    }
                ),
                encoding="utf-8",
            )
            p_spawn = run_ctl(repo, "merge-wave", "--wave", "red", "--manifest", str(m_spawn), "--json")
            self.assertEqual(p_spawn.returncode, 2, p_spawn.stdout + p_spawn.stderr)
            self.assertIn("failed to spawn", json.loads(p_spawn.stdout)["reason"])
            refs_left = run_git(repo, "for-each-ref", "--format=%(refname)", "refs/kratos/red-pending/")
            self.assertEqual(refs_left, "")

            # 3. Governance blacklist covers `.agents/`, `GEMINI.md`, nested `AGENTS.md`, `.gitattributes`,
            #    and intra-segment `src/auth**` MUST NOT cross `/` into `src/auth_admin/keys.py`
            s_gov = make_shard_commit(
                repo,
                pre,
                "gov",
                {
                    ".agents/hooks.json": "{}\n",
                    "GEMINI.md": "hi\n",
                    "src/AGENTS.md": "hi\n",
                    ".gitattributes": "* -diff\n",
                    "src/auth_admin/keys.py": "SECRET = 1\n",
                },
                "escape attempt",
            )
            m_gov = write_manifest(
                root,
                "gov.json",
                [
                    {
                        "worker": "bad",
                        "commit": s_gov,
                        "allow": [".agents/**", "GEMINI.md", "src/AGENTS.md", ".gitattributes", "src/auth**"],
                    }
                ],
            )
            p_gov = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_gov), "--json")
            self.assertEqual(p_gov.returncode, 2, p_gov.stdout + p_gov.stderr)
            vmap = {v["file"]: v["code"] for v in json.loads(p_gov.stdout)["violations"]}
            self.assertEqual(vmap[".agents/hooks.json"], "GOVERNANCE_FILE_TOUCHED")
            self.assertEqual(vmap["GEMINI.md"], "GOVERNANCE_FILE_TOUCHED")
            self.assertEqual(vmap["src/AGENTS.md"], "GOVERNANCE_FILE_TOUCHED")
            self.assertEqual(vmap[".gitattributes"], "GOVERNANCE_FILE_TOUCHED")
            self.assertEqual(vmap["src/auth_admin/keys.py"], "OUT_OF_ALLOWLIST")

            # 4. `--skip-worktree` tampering on locked test MUST block GREEN_WAVE and be undone by rollback-wave
            s_ok = make_shard_commit(repo, pre, "ok", {"src/auth.py": "def ok(): return False\n# noop\n"}, "noop")
            m_ok = write_manifest(root, "ok.json", [{"worker": "c1", "commit": s_ok, "allow": ["src/auth.py"]}])
            run_git(repo, "update-index", "--skip-worktree", "tests/test_auth.py")
            (repo / "tests" / "test_auth.py").write_text("assert True  # TAMPERED\n", encoding="utf-8")
            p_sw = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "green",
                "--manifest",
                str(m_ok),
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--json",
            )
            self.assertEqual(p_sw.returncode, 2, p_sw.stdout + p_sw.stderr)
            self.assertEqual(json.loads(p_sw.stdout)["status"], "BLOCKED")

            p_rb = run_ctl(repo, "rollback-wave", "--pre-wave", pre, "--json")
            self.assertEqual(p_rb.returncode, 0, p_rb.stdout + p_rb.stderr)
            self.assertNotIn("TAMPERED", (repo / "tests" / "test_auth.py").read_text(encoding="utf-8"))

            # 5. Zero-net-diff wave returns exit 2 BOUNCE (EMPTY_WAVE), not exit 1 crash
            landed = commit_files(repo, {"src/already.py": "v = 1\n"}, "already landed")
            s_same = make_shard_commit(repo, pre, "same_as_landed", {"src/already.py": "v = 1\n"}, "same change")
            m_empty = write_manifest(root, "empty.json", [{"worker": "w1", "commit": s_same, "allow": ["src/already.py"]}])
            p_empty = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_empty), "--json")
            self.assertEqual(p_empty.returncode, 2, p_empty.stdout + p_empty.stderr)
            self.assertIn("EMPTY_WAVE", json.loads(p_empty.stdout)["reason"])
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), landed)

    def test_redteam_round2_shell_spawn_dual_flag_subdir_work_submod_and_multishard_pending_refs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            pre = commit_files(
                repo,
                {"src/app.py": "x = 1\n", "tests/test_dup.py": "assert True\n"},
                "base",
            )

            # 1. shell=True missing command returns rc=1/9009/127 -> MUST BOUNCE RED_WAVE (never emit token)
            s_red1 = make_shard_commit(repo, pre, "r1", {"tests/test_a.py": "assert 1 == 1\n"}, "red1")
            m_sh = root / "sh.json"
            m_sh.write_text(
                json.dumps(
                    {
                        "shards": [{"worker": "w1", "commit": s_red1, "allow": ["tests/test_a.py"]}],
                        "test_cmds": ["nonexistent_kratos_shell_cmd_xyz_999 --run"],
                    }
                ),
                encoding="utf-8",
            )
            p_sh = run_ctl(repo, "merge-wave", "--wave", "red", "--manifest", str(m_sh), "--json")
            self.assertEqual(p_sh.returncode, 2, p_sh.stdout + p_sh.stderr)
            self.assertIn("failed to spawn", json.loads(p_sh.stdout)["reason"])

            # 2. Dual --skip-worktree + --assume-unchanged (lowercase 's') cleanly undone by rollback-wave
            run_git(repo, "update-index", "--skip-worktree", "src/app.py")
            run_git(repo, "update-index", "--assume-unchanged", "src/app.py")
            (repo / "src" / "app.py").write_text("TAMPERED_DUAL\n", encoding="utf-8")
            p_rb = run_ctl(repo, "rollback-wave", "--pre-wave", pre, "--json")
            self.assertEqual(p_rb.returncode, 0, p_rb.stdout + p_rb.stderr)
            self.assertEqual((repo / "src" / "app.py").read_text(encoding="utf-8"), "x = 1\n")

            # 3. Subdir `fixtures/.work/` created by failing RED_WAVE test cleaned by `-e /.work/` (no deadlock)
            cmd_subwork = (
                f'"{sys.executable}" -B -S -c '
                '"import pathlib, sys; d = pathlib.Path(\'fixtures/.work\'); d.mkdir(parents=True); '
                '(d / \'s.json\').write_text(\'{}\'); sys.exit(1)"'
            )
            m_sw = write_manifest(root, "sw.json", [{"worker": "w1", "commit": s_red1, "allow": ["tests/test_a.py"]}])
            p_sw = run_ctl(repo, "merge-wave", "--wave", "red", "--manifest", str(m_sw), "--test-cmd", cmd_subwork, "--json")
            self.assertEqual(p_sw.returncode, 0, p_sw.stdout + p_sw.stderr)
            self.assertFalse((repo / "fixtures").exists())
            self.assertFalse((repo / ".work" / "integrator" / "red-inflight.json").exists())

            # 4. Nested `.gitattributes`, `.gitmodules`, and mode 160000 submodule gitlink blocked
            s_esc = make_shard_commit(
                repo,
                pre,
                "esc",
                {"src/.gitattributes": "*.py -diff\n", ".gitmodules": "[submodule]\n"},
                "esc",
            )
            orig = run_git(repo, "rev-parse", "--abbrev-ref", "HEAD")
            run_git(repo, "checkout", "-b", "submod_br", pre)
            run_git(repo, "update-index", "--add", "--cacheinfo", f"160000,{pre},src/submod")
            run_git(repo, "commit", "-m", "add gitlink")
            s_sub = run_git(repo, "rev-parse", "HEAD")
            run_git(repo, "checkout", orig)

            m_esc = write_manifest(
                root,
                "esc.json",
                [
                    {"worker": "w1", "commit": s_esc, "allow": ["src/**", ".gitmodules"]},
                    {"worker": "w2", "commit": s_sub, "allow": ["src/**"]},
                ],
            )
            p_esc = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_esc), "--json")
            self.assertEqual(p_esc.returncode, 2, p_esc.stdout + p_esc.stderr)
            vmap = {v["file"]: v["code"] for v in json.loads(p_esc.stdout)["violations"]}
            self.assertEqual(vmap["src/.gitattributes"], "GOVERNANCE_FILE_TOUCHED")
            self.assertEqual(vmap[".gitmodules"], "GOVERNANCE_FILE_TOUCHED")
            self.assertEqual(vmap["src/submod"], "SUBMODULE_FORBIDDEN")

            # 5. RED_WAVE EMPTY_WAVE blocked + multi-shard pending ref pruned + failed retry preserves live token
            s_dup = make_shard_commit(repo, pre, "dup", {"tests/test_dup.py": "assert True\n# diff\n"}, "dup1")
            landed2 = commit_files(repo, {"tests/test_dup.py": "assert True\n# diff\n"}, "land same")
            m_edup = write_manifest(root, "edup.json", [{"worker": "w1", "commit": s_dup, "allow": ["tests/test_dup.py"]}])
            p_edup = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m_edup),
                "--test-cmd",
                f'"{sys.executable}" -B -S -c "import sys; sys.exit(1)"',
                "--json",
            )
            self.assertEqual(p_edup.returncode, 2, p_edup.stdout + p_edup.stderr)
            self.assertIn("EMPTY_WAVE", json.loads(p_edup.stdout)["reason"])

            s_m1 = make_shard_commit(repo, landed2, "m1", {"tests/test_m1.py": "assert False\n"}, "m1")
            s_m2 = make_shard_commit(repo, landed2, "m2", {"tests/test_m2.py": "assert False\n"}, "m2")
            m_multi = write_manifest(
                root,
                "multi.json",
                [
                    {"worker": "w1", "commit": s_m1, "allow": ["tests/test_m1.py"]},
                    {"worker": "w2", "commit": s_m2, "allow": ["tests/test_m2.py"]},
                ],
            )
            p_ok1 = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m_multi),
                "--test-cmd",
                f'"{sys.executable}" -B -S -c "import sys; sys.exit(1)"',
                "--json",
            )
            self.assertEqual(p_ok1.returncode, 0, p_ok1.stdout + p_ok1.stderr)
            tok_ok = json.loads(p_ok1.stdout)["confirm_token"]

            p_bad_retry = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m_multi),
                "--test-cmd",
                f'"{sys.executable}" -B -S -c "import sys; sys.exit(0)"',
                "--json",
            )
            self.assertEqual(p_bad_retry.returncode, 2)
            p_rb2 = run_ctl(repo, "rollback-wave", "--pre-wave", landed2, "--json")
            self.assertEqual(p_rb2.returncode, 0, p_rb2.stdout + p_rb2.stderr)
            self.assertEqual(run_git(repo, "for-each-ref", "--format=%(refname)", "refs/kratos/red-pending/"), "")
            p_after = run_ctl(
                repo, "merge-wave", "--wave", "red", "--manifest", str(m_multi), "--confirm-token", tok_ok, "--json"
            )
            self.assertEqual(p_after.returncode, 2)

    def test_redteam_round2_hardening_same_name_tag_checkout_hijack_cas_preserve_and_corrupt_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            commit_files(repo, {".gitignore": ".work/\n", "src/a.py": "x = 1\n"}, "base")
            run_git(repo, "checkout", "-b", "feat/v1")
            pre = run_git(repo, "rev-parse", "HEAD")
            run_git(repo, "tag", "feat/v1", pre)

            s_red = make_shard_commit(repo, pre, "r1", {"tests/test_v1.py": "assert False\n"}, "red v1")
            m_red = write_manifest(root, "m_red.json", [{"worker": "rt", "commit": s_red, "allow": ["tests/test_v1.py"]}])
            p_r1 = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m_red),
                "--test-cmd",
                f'"{sys.executable}" -B -S -c "import sys; sys.exit(1)"',
                "--json",
            )
            self.assertEqual(p_r1.returncode, 0, p_r1.stdout + p_r1.stderr)
            self.assertEqual(run_git(repo, "symbolic-ref", "HEAD"), "refs/heads/feat/v1")
            tok = json.loads(p_r1.stdout)["confirm_token"]

            p_r2 = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m_red),
                "--confirm-token",
                tok,
                "--message",
                "test(red): v1",
                "--json",
            )
            self.assertEqual(p_r2.returncode, 0, p_r2.stdout + p_r2.stderr)
            self.assertEqual(run_git(repo, "symbolic-ref", "HEAD"), "refs/heads/feat/v1")

            pre2 = run_git(repo, "rev-parse", "HEAD")
            s_g = make_shard_commit(repo, pre2, "g1", {"src/a.py": "x = 2\n"}, "impl v1")
            m_g = write_manifest(root, "m_g.json", [{"worker": "w1", "commit": s_g, "allow": ["src/a.py"]}])

            hijack_cmd = f'"{sys.executable}" -B -S -c "import subprocess; subprocess.run([\'git\', \'checkout\', \'-B\', \'hijack\'], check=True)"'
            p_hj = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_g), "--test-cmd", hijack_cmd, "--json")
            self.assertEqual(p_hj.returncode, 2, p_hj.stdout + p_hj.stderr)
            self.assertEqual(run_git(repo, "symbolic-ref", "HEAD"), "refs/heads/feat/v1")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre2)

            del_cmd = f'"{sys.executable}" -B -S -c "import subprocess; subprocess.run([\'git\', \'branch\', \'-D\', \'feat/v1\'], check=True)"'
            p_del = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_g), "--test-cmd", del_cmd, "--json")
            self.assertEqual(p_del.returncode, 2, p_del.stdout + p_del.stderr)
            self.assertEqual(run_git(repo, "symbolic-ref", "HEAD"), "refs/heads/feat/v1")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre2)

            conc_sha = make_shard_commit(repo, pre2, "conc", {"src/conc.py": "c = 9\n"}, "concurrent commit")
            adv_cmd = (
                f'"{sys.executable}" -B -S -c '
                f'"import subprocess; subprocess.run([\'git\', \'update-ref\', \'refs/heads/feat/v1\', \'{conc_sha}\'], check=True)"'
            )
            p_conc = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_g), "--test-cmd", adv_cmd, "--json")
            self.assertEqual(p_conc.returncode, 2, p_conc.stdout + p_conc.stderr)
            self.assertEqual(run_git(repo, "symbolic-ref", "HEAD"), "refs/heads/feat/v1")
            self.assertEqual(run_git(repo, "rev-parse", "refs/heads/feat/v1"), conc_sha)
            run_git(repo, "reset", "--hard", pre2)
            p_ok = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_g), "--message", "feat: v1", "--json")
            self.assertEqual(p_ok.returncode, 0, p_ok.stdout + p_ok.stderr)
            self.assertEqual(run_git(repo, "symbolic-ref", "HEAD"), "refs/heads/feat/v1")

            cur = run_git(repo, "rev-parse", "HEAD")
            w_inf = repo / ".work" / "integrator" / "wave-inflight.json"
            w_inf.parent.mkdir(parents=True, exist_ok=True)
            w_inf.write_text("[]\n", encoding="utf-8")
            p_cor = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_g), "--json")
            self.assertEqual(p_cor.returncode, 2, p_cor.stdout + p_cor.stderr)
            self.assertEqual(json.loads(p_cor.stdout)["status"], "BLOCKED")
            p_cor_rb = run_ctl(repo, "rollback-wave", "--pre-wave", cur, "--json")
            self.assertEqual(p_cor_rb.returncode, 0, p_cor_rb.stdout + p_cor_rb.stderr)
            self.assertFalse(w_inf.exists())


if __name__ == "__main__":
    unittest.main()
