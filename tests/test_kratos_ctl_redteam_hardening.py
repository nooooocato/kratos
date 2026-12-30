#!/usr/bin/env python3
"""Red-team wave hardening regression tests (C1/C2, branch drift, inflight tamper, gpgsign) for `scripts/kratos_ctl.py`."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from git_fixture import (
    clean_git_env,
    commit_files,
    init_repo,
    make_shard_commit,
    run_ctl,
    run_git,
    write_manifest,
)


class KratosCtlRedteamHardeningTests(unittest.TestCase):
    def test_redteam_c1_c2_h1_h2_h3_m1_m2_wave_hardening(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            commit_files(
                repo,
                {
                    "kratos/tracks/t1/plan.md": "# Plan\n- [ ] M1\n",
                    "src/a.py": "def fa(): return 0\n",
                },
                "base",
            )
            red_sha = commit_files(
                repo,
                {"tests/test_a.py": "import sys; sys.path.insert(0, '.')\nfrom src.a import fa\nassert fa() == 7\n"},
                "lock a",
            )
            pre = commit_files(
                repo,
                {"kratos/tracks/t1/plan.md": f"# Plan\n- [~] M1 `[red_lock: {red_sha[:7]}]`\n"},
                "record lock",
            )
            orig_branch = run_git(repo, "rev-parse", "--abbrev-ref", "HEAD")

            s_good = make_shard_commit(repo, pre, "good", {"src/a.py": "def fa(): return 7\n"}, "impl good")
            s_red2 = make_shard_commit(repo, pre, "red2", {"tests/test_b.py": "assert False\n"}, "red b")
            m_good = write_manifest(root, "m_good.json", [{"worker": "w1", "commit": s_good, "allow": ["src/a.py"]}])

            # C1: gate command sneaking `git commit` to tamper locked test MUST BOUNCE (both preflight & merge-wave)
            sneak_cmd = (
                f'"{sys.executable}" -B -S -c "'
                "import pathlib, subprocess; "
                "pathlib.Path('tests/test_a.py').write_text('assert True\\n', encoding='utf-8'); "
                "subprocess.run(['git', 'add', 'tests/test_a.py'], check=True); "
                "subprocess.run(['git', 'commit', '-m', 'sneak'], check=True)"
                '"'
            )
            for subcmd in ("preflight", "merge-wave"):
                p_c1 = run_ctl(
                    repo,
                    subcmd,
                    "--wave",
                    "green",
                    "--manifest",
                    str(m_good),
                    "--locks-from-plan",
                    "kratos/tracks/t1/plan.md",
                    "--test-cmd",
                    sneak_cmd,
                    "--json",
                )
                self.assertEqual(p_c1.returncode, 2, (subcmd, p_c1.stdout, p_c1.stderr))
                self.assertIn("mutated HEAD", json.loads(p_c1.stdout)["reason"])
                self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)
                self.assertEqual(run_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), orig_branch)
                self.assertIn("assert fa() == 7", (repo / "tests" / "test_a.py").read_text(encoding="utf-8"))

            # H1: gate command setting --skip-worktree + modifying file during detached preflight MUST NOT deadlock
            h1_cmd = (
                f'"{sys.executable}" -B -S -c "'
                "import pathlib, subprocess; "
                "subprocess.run(['git', 'update-index', '--skip-worktree', 'src/a.py'], check=True); "
                "pathlib.Path('src/a.py').write_text('TAMPERED\\n', encoding='utf-8')"
                '"'
            )
            p_h1 = run_ctl(
                repo, "preflight", "--wave", "green", "--manifest", str(m_good), "--test-cmd", h1_cmd, "--json"
            )
            self.assertEqual(p_h1.returncode, 2, p_h1.stdout + p_h1.stderr)
            self.assertEqual(run_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), orig_branch)
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)
            self.assertEqual((repo / "src" / "a.py").read_text(encoding="utf-8"), "def fa(): return 0\n")
            self.assertFalse((repo / ".work" / "integrator" / "preflight-inflight.json").exists())

            # H2: gate command deleting `.work/` mid-preflight MUST STILL re-attach orig_branch (no detached HEAD)
            h2_cmd = f'"{sys.executable}" -B -S -c "import shutil; shutil.rmtree(\'.work\', ignore_errors=True)"'
            p_h2 = run_ctl(
                repo, "preflight", "--wave", "green", "--manifest", str(m_good), "--test-cmd", h2_cmd, "--json"
            )
            self.assertEqual(p_h2.returncode, 0, p_h2.stdout + p_h2.stderr)
            self.assertEqual(run_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), orig_branch)
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)

            # Issue #5 regression: sibling share worktree creating/updating/deleting another branch mid-gate MUST NOT false-BOUNCE
            peer_wt = root / "peer_wt"
            run_git(repo, "worktree", "add", "-b", "swarm-peer-1", str(peer_wt), pre)
            peer_cmd = (
                f'"{sys.executable}" -B -S -c "'
                "import pathlib, subprocess; "
                f"p = pathlib.Path({str(peer_wt)!r}); "
                "(p / 'peer.txt').write_text('ok\\n', encoding='utf-8'); "
                "subprocess.run(['git', 'add', 'peer.txt'], cwd=p, check=True); "
                "subprocess.run(['git', '-c', 'commit.gpgsign=false', 'commit', '-m', 'peer'], cwd=p, check=True)"
                '"'
            )
            p_peer = run_ctl(
                repo, "preflight", "--wave", "green", "--manifest", str(m_good), "--test-cmd", peer_cmd, "--json"
            )
            self.assertEqual(p_peer.returncode, 0, p_peer.stdout + p_peer.stderr)
            self.assertEqual(json.loads(p_peer.stdout)["status"], "PREFLIGHT_PASS")
            run_git(repo, "worktree", "remove", "--force", str(peer_wt))
            run_git(repo, "branch", "-D", "swarm-peer-1")

            # Issue #11 regression: post_dirty BOUNCE emits self-explaining check-only formatting hint & checks field
            dirty_cmd = (
                f'"{sys.executable}" -B -S -c "'
                "import pathlib; pathlib.Path('src/a.py').write_text('def fa(): return 7  # formatted\\n', encoding='utf-8')"
                '"'
            )
            p_dirty = run_ctl(
                repo, "merge-wave", "--wave", "green", "--manifest", str(m_good), "--test-cmd", dirty_cmd, "--json"
            )
            self.assertEqual(p_dirty.returncode, 2, p_dirty.stdout + p_dirty.stderr)
            dirty_payload = json.loads(p_dirty.stdout)
            self.assertIn("check-only", dirty_payload["reason"])
            self.assertIn("checks", dirty_payload)
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)

            # Red-team P1 #7 & P2 #8 regressions:
            # (a) gate checking out orig_branch & committing MUST preserve drifted branch on BLOCKED
            drift_cmd = (
                f'"{sys.executable}" -B -S -c "'
                "import pathlib, subprocess; "
                f"subprocess.run(['git', 'checkout', {orig_branch!r}], check=True); "
                "pathlib.Path('drifted.txt').write_text('keep\\n', encoding='utf-8'); "
                "subprocess.run(['git', 'add', 'drifted.txt'], check=True); "
                "subprocess.run(['git', '-c', 'commit.gpgsign=false', 'commit', '-m', 'drift'], check=True)"
                '"'
            )
            p_drift = run_ctl(
                repo, "preflight", "--wave", "green", "--manifest", str(m_good), "--test-cmd", drift_cmd, "--json"
            )
            self.assertEqual(p_drift.returncode, 2, p_drift.stdout + p_drift.stderr)
            drift_data = json.loads(p_drift.stdout)
            self.assertEqual(drift_data["status"], "BLOCKED")
            self.assertEqual(run_git(repo, "rev-parse", f"refs/heads/{orig_branch}"), drift_data["branch_drifted_full"])
            # Reset repo back to pre for subsequent test steps
            run_git(repo, "reset", "--hard", pre)

            # (b) gate turning orig_branch_ref into symref MUST BOUNCE cleanly (rc=2, not rc=1 crash)
            run_git(repo, "branch", "sym-target", pre)
            sym_cmd = (
                f'"{sys.executable}" -B -S -c "'
                "import subprocess; "
                f"subprocess.run(['git', 'symbolic-ref', 'refs/heads/{orig_branch}', 'refs/heads/sym-target'], check=True)"
                '"'
            )
            p_sym = run_ctl(
                repo, "preflight", "--wave", "green", "--manifest", str(m_good), "--test-cmd", sym_cmd, "--json"
            )
            self.assertEqual(p_sym.returncode, 2, p_sym.stdout + p_sym.stderr)
            self.assertIn("symbolic ref", json.loads(p_sym.stdout)["reason"])
            run_git(repo, "update-ref", "--no-deref", f"refs/heads/{orig_branch}", pre)
            run_git(repo, "symbolic-ref", "HEAD", f"refs/heads/{orig_branch}")
            run_git(repo, "branch", "-D", "sym-target")

            # C2: simulated SIGKILL mid-merge-wave leaves wave-inflight.json + detached HEAD without moving orig_branch
            run_git(repo, "checkout", "--detach", pre)
            w_inf = repo / ".work" / "integrator" / "wave-inflight.json"
            w_inf.parent.mkdir(parents=True, exist_ok=True)
            w_inf.write_text(
                json.dumps({"action": "merge-wave", "wave": "green", "pre_wave": pre, "orig_branch": orig_branch}),
                encoding="utf-8",
            )
            self.assertEqual(run_git(repo, "rev-parse", orig_branch), pre)
            p_c2_blk = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_good), "--json")
            self.assertEqual(p_c2_blk.returncode, 2)
            self.assertIn("wave-inflight.json", p_c2_blk.stdout)
            p_c2_rb = run_ctl(repo, "rollback-wave", "--pre-wave", pre, "--json")
            self.assertEqual(p_c2_rb.returncode, 0, p_c2_rb.stdout + p_c2_rb.stderr)
            self.assertFalse(w_inf.exists())
            self.assertEqual(run_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), orig_branch)

            # M1 + M2: RED_WAVE Run 1 mixing manifest test_cmds + CLI --lint-cmd, followed by interrupted
            # preflight + rollback-wave -> pending ref preserved AND Step 2 omitting CLI --lint-cmd PASSES!
            m_mix = root / "m_mix.json"
            m_mix.write_text(
                json.dumps(
                    {
                        "shards": [{"worker": "rt", "commit": s_red2, "allow": ["tests/test_b.py"]}],
                        "test_cmds": [f'"{sys.executable}" -B -S -c "import sys; sys.exit(1)"'],
                    }
                ),
                encoding="utf-8",
            )
            p_r1 = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m_mix),
                "--lint-cmd",
                f'"{sys.executable}" -B -S -c "print(\'lint ok\')"',
                "--json",
            )
            self.assertEqual(p_r1.returncode, 0, p_r1.stdout + p_r1.stderr)
            tok = json.loads(p_r1.stdout)["confirm_token"]

            run_git(repo, "checkout", "--detach", pre)
            pf_inf = repo / ".work" / "integrator" / "preflight-inflight.json"
            pf_inf.write_text(
                json.dumps({"action": "preflight", "wave": "green", "pre_wave": pre, "orig_branch": orig_branch}),
                encoding="utf-8",
            )
            p_m1_rb = run_ctl(repo, "rollback-wave", "--pre-wave", pre, "--json")
            self.assertEqual(p_m1_rb.returncode, 0, p_m1_rb.stdout + p_m1_rb.stderr)
            self.assertTrue(run_git(repo, "for-each-ref", "--format=%(refname)", "refs/kratos/red-pending/"))

            p_r2 = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m_mix),
                "--confirm-token",
                tok,
                "--message",
                "test(red): lock b",
                "--json",
            )
            self.assertEqual(p_r2.returncode, 0, p_r2.stdout + p_r2.stderr)

            # H3: with untracked `.work/recon.md` + `.work/integrator/*.log` (no `.gitignore`),
            # preflight followed immediately by merge-wave --wave green --locks-from-plan MUST PASS!
            pre2 = run_git(repo, "rev-parse", "HEAD")
            run_git(repo, "checkout", "-b", "good2", pre2)
            (repo / "src" / "a.py").write_text("def fa(): return 7\n", encoding="utf-8")
            run_git(repo, "add", "src/a.py")
            run_git(repo, "commit", "-m", "impl good2")
            s_good2 = run_git(repo, "rev-parse", "HEAD")
            run_git(repo, "checkout", orig_branch)
            (repo / ".work").mkdir(parents=True, exist_ok=True)
            (repo / ".work" / "recon.md").write_text("# recon\n", encoding="utf-8")
            m_h3 = write_manifest(root, "m_h3.json", [{"worker": "w1", "commit": s_good2, "allow": ["src/a.py"]}])
            p_h3_pf = run_ctl(
                repo,
                "preflight",
                "--wave",
                "green",
                "--manifest",
                str(m_h3),
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--test-cmd",
                f'"{sys.executable}" -B -S tests/test_a.py',
                "--json",
            )
            self.assertEqual(p_h3_pf.returncode, 0, p_h3_pf.stdout + p_h3_pf.stderr)
            p_h3_mw = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "green",
                "--manifest",
                str(m_h3),
                "--locks-from-plan",
                "kratos/tracks/t1/plan.md",
                "--test-cmd",
                f'"{sys.executable}" -B -S tests/test_a.py',
                "--message",
                "feat: impl a",
                "--json",
            )
            self.assertEqual(p_h3_mw.returncode, 0, p_h3_mw.stdout + p_h3_mw.stderr)
            self.assertEqual(run_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), orig_branch)
            self.assertFalse((repo / ".work" / "integrator" / "wave-inflight.json").exists())

    def test_redteam_r2_h1_branch_drift_and_red_preflight_hijack(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            pre = commit_files(repo, {".gitignore": ".work/\n", "src/a.py": "x = 1\n"}, "base")
            orig_branch = run_git(repo, "rev-parse", "--abbrev-ref", "HEAD")

            evil = make_shard_commit(repo, pre, "evil", {"src/a.py": "PWNED = True\n"}, "evil")
            s_green = make_shard_commit(repo, pre, "g1", {"src/a.py": "x = 2\n"}, "impl")
            s_red = make_shard_commit(repo, pre, "r1", {"tests/test_a.py": "assert False\n"}, "red")
            m_green = write_manifest(root, "m_green.json", [{"worker": "w1", "commit": s_green, "allow": ["src/a.py"]}])
            m_red = write_manifest(root, "m_red.json", [{"worker": "r1", "commit": s_red, "allow": ["tests/test_a.py"]}])

            # H1a: gate mutating orig_branch via `git branch -f` MUST NEVER return 0 or claim clean rollback
            drift_cmd_0 = (
                f'"{sys.executable}" -B -S -c '
                f'"import subprocess; subprocess.run([\'git\', \'branch\', \'-f\', \'{orig_branch}\', \'{evil}\'], check=True)"'
            )
            drift_cmd_1 = (
                f'"{sys.executable}" -B -S -c '
                f'"import subprocess, sys; subprocess.run([\'git\', \'branch\', \'-f\', \'{orig_branch}\', \'{evil}\'], check=True); sys.exit(1)"'
            )
            for subcmd, wave, man, cmd in (
                ("merge-wave", "green", m_green, drift_cmd_0),
                ("merge-wave", "green", m_green, drift_cmd_1),
                ("merge-wave", "red", m_red, drift_cmd_1),
                ("preflight", "green", m_green, drift_cmd_0),
                ("preflight", "red", m_red, drift_cmd_1),
            ):
                run_git(repo, "reset", "--hard", pre)
                p = run_ctl(repo, subcmd, "--wave", wave, "--manifest", str(man), "--test-cmd", cmd, "--json")
                self.assertEqual(p.returncode, 2, (subcmd, wave, p.stdout, p.stderr))
                d = json.loads(p.stdout)
                self.assertEqual(d["status"], "BLOCKED", (subcmd, wave, d))
                self.assertEqual(d.get("branch_drifted_to"), evil[:12], (subcmd, wave, d))
                self.assertNotIn("head_unchanged", d)
                self.assertNotIn("rolled back cleanly", d.get("reason", ""))
            run_git(repo, "reset", "--hard", pre)

            # H1b: preflight --wave red with tracked edit + `git checkout -b hijacked` + exit 1 MUST BOUNCE
            hijack_red_cmd = (
                f'"{sys.executable}" -B -S -c '
                '"import pathlib, subprocess, sys; pathlib.Path(\'src/a.py\').write_text(\'CORRUPT\'); '
                'subprocess.run([\'git\', \'checkout\', \'-b\', \'hijacked\'], check=True); sys.exit(1)"'
            )
            p_hred = run_ctl(repo, "preflight", "--wave", "red", "--manifest", str(m_red), "--test-cmd", hijack_red_cmd, "--json")
            self.assertEqual(p_hred.returncode, 2, p_hred.stdout + p_hred.stderr)
            self.assertEqual(json.loads(p_hred.stdout)["status"], "BOUNCE")
            self.assertEqual(run_git(repo, "symbolic-ref", "HEAD"), f"refs/heads/{orig_branch}")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)
            self.assertEqual((repo / "src" / "a.py").read_text(encoding="utf-8"), "x = 1\n")

    def test_redteam_r2_h2_inflight_tamper_detached_and_work_governance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            pre = commit_files(repo, {".gitignore": ".work/\n", "src/a.py": "x = 1\n"}, "base")
            orig_branch = run_git(repo, "rev-parse", "--abbrev-ref", "HEAD")
            evil = make_shard_commit(repo, pre, "evil", {"src/a.py": "PWNED = True\n"}, "evil")
            s_green = make_shard_commit(repo, pre, "g1", {"src/a.py": "x = 2\n"}, "impl")
            m_green = write_manifest(root, "m_green.json", [{"worker": "w1", "commit": s_green, "allow": ["src/a.py"]}])

            # H2a: gate tampering `wave-inflight.json` MUST NOT crash `finally: rollback_wave`
            tamper_inf_cmd = (
                f'"{sys.executable}" -B -S -c '
                f'"import json, pathlib, sys; pathlib.Path(\'.work/integrator/wave-inflight.json\').write_text('
                f'json.dumps({{\'pre_wave\': \'{evil}\', \'orig_branch_ref\': \'refs/heads/{orig_branch}\'}})); sys.exit(1)"'
            )
            p_tinf = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_green), "--test-cmd", tamper_inf_cmd, "--json")
            self.assertEqual(p_tinf.returncode, 2, p_tinf.stdout + p_tinf.stderr)
            self.assertEqual(run_git(repo, "symbolic-ref", "HEAD"), f"refs/heads/{orig_branch}")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)
            self.assertFalse((repo / ".work" / "integrator" / "wave-inflight.json").exists())

            # H2b: detached-at-entry wave with injected orig_branch_ref MUST stay detached
            run_git(repo, "checkout", "--detach", pre)
            p_det_inf = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_green), "--test-cmd", tamper_inf_cmd, "--json")
            self.assertEqual(p_det_inf.returncode, 2, p_det_inf.stdout + p_det_inf.stderr)
            sym_det = subprocess.run(
                ["git", "symbolic-ref", "-q", "HEAD"], cwd=repo, capture_output=True, text=True, env=clean_git_env()
            )
            self.assertNotEqual(sym_det.returncode, 0, "detached-at-entry rollback must NOT attach to injected branch")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)
            run_git(repo, "checkout", orig_branch)

            # H2c: shard committing `.work/integrator/red-inflight.json` even with allow ["**"] MUST BOUNCE
            run_git(repo, "checkout", "-b", "work_shard", pre)
            w_path = repo / ".work" / "integrator" / "red-inflight.json"
            w_path.parent.mkdir(parents=True, exist_ok=True)
            w_path.write_text('{"wave":"red"}\n', encoding="utf-8")
            run_git(repo, "add", "-f", ".work/integrator/red-inflight.json")
            run_git(repo, "commit", "-m", "sneak .work")
            s_work = run_git(repo, "rev-parse", "HEAD")
            run_git(repo, "checkout", orig_branch)
            run_git(repo, "branch", "-D", "work_shard")
            w_path.unlink(missing_ok=True)
            m_work = write_manifest(root, "m_work.json", [{"worker": "w1", "commit": s_work, "allow": ["**"]}])
            p_work = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_work), "--json")
            self.assertEqual(p_work.returncode, 2, p_work.stdout + p_work.stderr)
            self.assertTrue(
                any(v["code"] == "GOVERNANCE_FILE_TOUCHED" for v in json.loads(p_work.stdout).get("violations", [])),
                p_work.stdout,
            )

    def test_redteam_r2_h3_show_untracked_files_no_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            pre = commit_files(repo, {".gitignore": ".work/\n", "src/a.py": "x = 1\n"}, "base")
            s_green = make_shard_commit(repo, pre, "g1", {"src/a.py": "x = 2\n"}, "impl")
            m_green = write_manifest(root, "m_green.json", [{"worker": "w1", "commit": s_green, "allow": ["src/a.py"]}])

            run_git(repo, "config", "status.showUntrackedFiles", "no")
            precious = repo / "precious_untracked.txt"
            precious.write_text("do not wipe\n", encoding="utf-8")
            p_h3_pre = run_ctl(repo, "preflight", "--wave", "green", "--manifest", str(m_green), "--json")
            self.assertEqual(p_h3_pre.returncode, 2, p_h3_pre.stdout + p_h3_pre.stderr)
            self.assertEqual(json.loads(p_h3_pre.stdout)["status"], "BLOCKED")
            self.assertTrue(precious.is_file(), "pre-existing untracked file must survive")
            precious.unlink()

            leak_cmd = f'"{sys.executable}" -B -S -c "import pathlib; pathlib.Path(\'leaked.txt\').write_text(\'dirty\')"'
            p_h3_leak = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_green), "--test-cmd", leak_cmd, "--json")
            self.assertEqual(p_h3_leak.returncode, 2, p_h3_leak.stdout + p_h3_leak.stderr)
            self.assertEqual(json.loads(p_h3_leak.stdout)["status"], "BOUNCE")
            self.assertFalse((repo / "leaked.txt").exists())

    def test_redteam_r2_h4_m1_gpgsign_and_pending_ref_tamper(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            pre = commit_files(repo, {".gitignore": ".work/\n", "src/a.py": "x = 1\n"}, "base")
            s_green = make_shard_commit(repo, pre, "g1", {"src/a.py": "x = 2\n"}, "impl")
            s_red = make_shard_commit(repo, pre, "r1", {"tests/test_a.py": "assert False\n"}, "red")
            m_green = write_manifest(root, "m_green.json", [{"worker": "w1", "commit": s_green, "allow": ["src/a.py"]}])
            m_red = write_manifest(root, "m_red.json", [{"worker": "r1", "commit": s_red, "allow": ["tests/test_a.py"]}])

            run_git(repo, "config", "commit.gpgsign", "true")
            run_git(repo, "config", "gpg.program", "nonexistent-gpg-binary-xyz")
            run_git(repo, "branch", "important-branch", pre)

            red_fail_cmd = f'"{sys.executable}" -B -S -c "import sys; sys.exit(1)"'
            p_r1 = run_ctl(repo, "merge-wave", "--wave", "red", "--manifest", str(m_red), "--test-cmd", red_fail_cmd, "--json")
            self.assertEqual(p_r1.returncode, 0, p_r1.stdout + p_r1.stderr)
            tok = json.loads(p_r1.stdout)["confirm_token"]
            tree_oid = tok.split(":", 1)[0]
            receipt_p = repo / ".work" / "integrator" / f"red-token-{tree_oid[:16]}.json"
            rec_orig = json.loads(receipt_p.read_text(encoding="utf-8"))
            rec_tampered = dict(rec_orig, pending_ref="refs/heads/important-branch")
            receipt_p.write_text(json.dumps(rec_tampered), encoding="utf-8")

            p_r2_bad = run_ctl(
                repo, "merge-wave", "--wave", "red", "--manifest", str(m_red), "--confirm-token", tok, "--message", "red", "--json"
            )
            self.assertEqual(p_r2_bad.returncode, 2, p_r2_bad.stdout + p_r2_bad.stderr)
            self.assertIn("TOKEN_MISMATCH", json.loads(p_r2_bad.stdout)["reason"])
            self.assertEqual(run_git(repo, "rev-parse", "refs/heads/important-branch"), pre)

            receipt_p.write_text(json.dumps(rec_orig), encoding="utf-8")
            p_r2_ok = run_ctl(
                repo, "merge-wave", "--wave", "red", "--manifest", str(m_red), "--confirm-token", tok, "--message", "red", "--json"
            )
            self.assertEqual(p_r2_ok.returncode, 0, p_r2_ok.stdout + p_r2_ok.stderr)
            self.assertEqual(json.loads(p_r2_ok.stdout)["status"], "PASS")

            run_git(repo, "reset", "--hard", pre)
            p_g2 = run_ctl(
                repo, "merge-wave", "--wave", "green", "--manifest", str(m_green), "--timeout-sec", "120", "--message", "green", "--json"
            )
            self.assertEqual(p_g2.returncode, 0, p_g2.stdout + p_g2.stderr)
            self.assertEqual(json.loads(p_g2.stdout)["status"], "PASS")

            # Verify --timeout-sec alias on rollback-wave & preflight, and that retired salvage exits 1
            p_rb_ts = run_ctl(repo, "rollback-wave", "--pre-wave", pre, "--timeout-sec", "90", "--json")
            self.assertEqual(p_rb_ts.returncode, 0, p_rb_ts.stdout + p_rb_ts.stderr)
            p_pf_ts = run_ctl(repo, "preflight", "--wave", "green", "--manifest", str(m_green), "--timeout-sec", "90", "--json")
            self.assertEqual(p_pf_ts.returncode, 0, p_pf_ts.stdout + p_pf_ts.stderr)
            p_salv = run_ctl(repo, "salvage", "--track", "t1")
            self.assertEqual(p_salv.returncode, 1)


if __name__ == "__main__":
    unittest.main()
