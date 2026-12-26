#!/usr/bin/env python3
"""TDD & red-team unit tests for stateless Kratos wave controller `scripts/kratos_ctl.py`."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "kratos_ctl.py"


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def run_git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_clean_env(),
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


def make_shard_commit(repo: Path, base_sha: str, branch: str, files: dict[str, str], msg: str) -> str:
    orig_ref = run_git(repo, "symbolic-ref", "HEAD")
    orig_branch = orig_ref[len("refs/heads/") :] if orig_ref.startswith("refs/heads/") else orig_ref
    run_git(repo, "checkout", "-b", branch, base_sha)
    sha = commit_files(repo, files, msg)
    run_git(repo, "switch", orig_branch)
    return sha


def run_ctl(repo: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPT), *extra, "--repo", str(repo)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def write_manifest(directory: Path, name: str, shards: list[dict]) -> Path:
    p = directory / name
    p.write_text(json.dumps({"shards": shards}, indent=2), encoding="utf-8")
    return p


class KratosCtlTests(unittest.TestCase):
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
                f'"{sys.executable}" -B -m py_compile src/pkg.py src/a.py src/b.py',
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
                f'"{sys.executable}" -B -m py_compile tests/test_a.py tests/test_b.py',
                "--test-cmd",
                f'"{sys.executable}" -B tests/test_a.py',
                "--test-cmd",
                f'"{sys.executable}" -B tests/test_b.py',
                "--json",
            )
            self.assertEqual(p_red1.returncode, 0, p_red1.stdout + p_red1.stderr)
            d_red1 = json.loads(p_red1.stdout)
            self.assertEqual(d_red1["status"], "AWAITING_CONFIRM")
            token = d_red1["confirm_token"]
            # Main HEAD MUST NOT have moved during Run 1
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
            # Verify non-merge commit with exactly 1 parent
            parents = run_git(repo, "rev-list", "--parents", "-n", "1", red_sha).split()
            self.assertEqual(len(parents), 2)

            # Coordinator records [red_lock: <sha>] in plan.md independently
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
                f'"{sys.executable}" -B tests/test_a.py',
                "--test-cmd",
                f'"{sys.executable}" -B tests/test_b.py',
                "--message",
                "feat: green wave",
                "--json",
            )
            self.assertEqual(p_green.returncode, 0, p_green.stdout + p_green.stderr)
            d_green = json.loads(p_green.stdout)
            self.assertEqual(d_green["status"], "PASS")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD~1"), head_locked)

    def test_preflight_blocks_governance_allowlist_locked_overlap_and_mutable_branch_refs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            base = commit_files(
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

            # Mutable branch name rejected exit 1 (anti-TOCTOU)
            m_mut = write_manifest(
                root, "mut.json", [{"worker": "w1", "commit": "master", "allow": ["src/a.py"]}]
            )
            p_mut = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_mut))
            self.assertEqual(p_mut.returncode, 1)
            self.assertIn("immutable", p_mut.stderr)

            # Governance file, locked test, out-of-allowlist, and shard overlap all blocked BEFORE touching repo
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
            # Keep sentinel inside .work/ to verify rollback never wipes .work/
            sentinel = repo / ".work" / "keep.txt"
            sentinel.parent.mkdir(parents=True, exist_ok=True)
            sentinel.write_text("preserve me\n", encoding="utf-8")

            # Green wave with failing test auto-rolls back to base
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
                f'"{sys.executable}" -B tests/test_a.py',
                "--json",
            )
            self.assertEqual(p_bounce.returncode, 2, p_bounce.stdout + p_bounce.stderr)
            self.assertEqual(json.loads(p_bounce.stdout)["status"], "BOUNCE")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), base)
            self.assertFalse((repo / "src" / "b.py").exists())
            self.assertTrue(sentinel.exists())

            # Simulate leftover SQUASH_MSG + untracked junk + rollback-wave --rerun-cmd baseline fact check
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
                f'"{sys.executable}" -B tests/test_a.py',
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
                f'"{sys.executable}" -B tests/t.py',
                "--json",
            )
            self.assertEqual(p.returncode, 2)
            self.assertEqual(json.loads(p.stdout)["status"], "BOUNCE")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), base)

            # Lint failure in red wave also bounces without moving HEAD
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
                f'"{sys.executable}" -B -m py_compile tests/t2.py',
                "--test-cmd",
                f'"{sys.executable}" -B tests/t2.py',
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
            # Branch modifies src/a.py from base, while main also modifies src/a.py -> 3-way conflict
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

            # Timeout kills sleeping command and rolls back cleanly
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
                f'"{sys.executable}" -B -c "import time; time.sleep(30)"',
                "--timeout",
                "2",
                "--json",
            )
            self.assertEqual(p_to.returncode, 2, p_to.stdout + p_to.stderr)
            self.assertEqual(json.loads(p_to.stdout)["status"], "BOUNCE")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), head)
            self.assertFalse((repo / "src" / "b.py").exists())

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
            # 1. Legitimate [TEST_DISPUTE]: old_red locked tests/t.py, approved dispute revised tests/t.py
            #    and appended new_red to plan.md while keeping old_red anchor per PROTOCOL.md §4.2.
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
                f'"{sys.executable}" -B tests/t.py',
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

            # 2. Single-star `src/*.py` must NOT cross `/` into `src/deep/vault.py` (`src/**/*.py` required)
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

            # 3. Git symlink (mode 120000) pointing to ../AGENTS.md must be blocked as SYMLINK_FORBIDDEN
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

    def test_render_summary_never_hides_failing_fifth_or_later_check(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            base = commit_files(repo, {".gitignore": ".work/\n", "src/a.py": "x = 1\n"}, "base")
            shard = make_shard_commit(repo, base, "s1", {"src/a.py": "x = 2\n"}, "edit")
            m = root / "m.json"
            ok_cmd = [sys.executable, "-B", "-c", "print('ok')"]
            fail_cmd = [sys.executable, "-B", "-c", "import sys; print('BOOM_CHECK_6'); sys.exit(1)"]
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
            # Local gitignored toolchain/build artifacts (simulating .venv & Tauri web/dist)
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
                                "-c",
                                "from pathlib import Path; import sys; "
                                "sys.exit(0 if Path('.venv/Scripts/marker.txt').is_file() and Path('web/dist/index.html').is_file() else 1)",
                            ]
                        ],
                        "test_cmds": [[sys.executable, "-B", "tests/test_app.py"]],
                    }
                ),
                encoding="utf-8",
            )
            orig_branch = run_git(repo, "rev-parse", "--abbrev-ref", "HEAD")

            # Run 1 passes lint (proving .venv & web/dist visible!), returns AWAITING_CONFIRM,
            # restores branch & clean worktree, preserves .gitignore dirs, and pins pending ref.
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
            # Pending GC-pin ref must exist
            ref_chk = run_git(repo, "rev-parse", "--verify", f"refs/kratos/red-pending/{tree_oid[:16]}")
            self.assertTrue(len(ref_chk) == 40)

            # Red-team: tampering manifest shards on Step 2 must be rejected via manifest_hash binding!
            m_tamper = write_manifest(
                root, "red_tamper.json", [{"worker": "rt", "commit": alt_shard, "allow": ["tests/test_other.py"]}]
            )
            p_tamper = run_ctl(
                repo, "merge-wave", "--wave", "red", "--manifest", str(m_tamper), "--confirm-token", tok, "--json"
            )
            self.assertEqual(p_tamper.returncode, 2, p_tamper.stdout + p_tamper.stderr)
            self.assertIn("TOKEN_MISMATCH", p_tamper.stdout)

            # Valid Step 2 commits single non-merge <red_sha> and deletes pending ref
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
            # Pending ref cleaned up
            ref_gone = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "--verify", f"refs/kratos/red-pending/{tree_oid[:16]}"],
                capture_output=True,
                text=True,
                env=_clean_env(),
            )
            self.assertNotEqual(ref_gone.returncode, 0)

            # Red-team PoC-1: simulate SIGKILL mid-Run-1 (detached HEAD + wip commit + red-inflight.json)
            pre_crash = run_git(repo, "rev-parse", "HEAD")
            run_git(repo, "checkout", "--detach", pre_crash)
            commit_files(repo, {"tests/unverified.py": "assert False\n"}, "wip: crashed-red")
            # Branch ref NEVER moved!
            self.assertEqual(run_git(repo, "rev-parse", orig_branch), pre_crash)
            inflight = repo / ".work" / "integrator" / "red-inflight.json"
            inflight.parent.mkdir(parents=True, exist_ok=True)
            inflight.write_text(
                json.dumps({"wave": "red", "pre_wave": pre_crash, "orig_branch": orig_branch, "pid": 999999}),
                encoding="utf-8",
            )
            # Next merge-wave MUST block exit 2 even though `git status --porcelain` is empty!
            self.assertEqual(run_git(repo, "status", "--porcelain"), "")
            p_blk = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_tamper), "--json")
            self.assertEqual(p_blk.returncode, 2, p_blk.stdout + p_blk.stderr)
            self.assertEqual(json.loads(p_blk.stdout)["status"], "BLOCKED")
            self.assertIn("red-inflight.json", p_blk.stdout)

            # rollback-wave with mismatched --pre-wave (e.g. `HEAD` on detached wip) MUST refuse!
            p_bad_rec = run_ctl(repo, "rollback-wave", "--pre-wave", "HEAD")
            self.assertEqual(p_bad_rec.returncode, 1)
            self.assertEqual(run_git(repo, "rev-parse", orig_branch), pre_crash)

            # rollback-wave cleanly re-attaches original branch, resets to pre_crash, and deletes sentinel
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

            # 1. [red_lock: pending] in plan.md returns structured exit 2 BOUNCE (MALFORMED_LOCK_ANCHOR), not exit 1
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

            # 2. Manifest raw string + argv + env set/unset works seamlessly (zero shell escaping)
            head_clean = commit_files(repo, {"kratos/tracks/t1/plan.md": "# Plan\n- [ ] M1\n"}, "clean plan")
            shard2 = make_shard_commit(repo, head_clean, "s2", {"src/a.py": "x = 3\n"}, "edit2")
            m_env = root / "env.json"
            m_env.write_text(
                json.dumps(
                    {
                        "shards": [{"worker": "w1", "commit": shard2, "allow": ["src/a.py"]}],
                        "lint_cmds": [
                            f'"{sys.executable}" -B -c "import os; assert os.environ.get(\'KRATOS_TEST_FLAG\') == \'yes\'"'
                        ],
                        "test_cmds": [
                            [
                                sys.executable,
                                "-B",
                                "-c",
                                "import os; assert 'KRATOS_UNSET_VAR' not in os.environ; s = \"a'b\"; assert s == \"a'b\"",
                            ]
                        ],
                        "env": {"KRATOS_TEST_FLAG": "yes", "KRATOS_UNSET_VAR": None},
                    }
                ),
                encoding="utf-8",
            )
            # Mixing manifest lint_cmds with CLI --lint-cmd fails exit 1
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

            # Passing cleanly with env unset (even if parent env had KRATOS_UNSET_VAR=1)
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

            # 3. Windows BatBadBut guard: manifest argv calling .cmd (even with trailing space/dot or relative cwd)
            #    must fail exit 1 BEFORE touching HEAD (zero wip: leak on branch!)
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
                    # Branch HEAD MUST NOT have moved to a dirty `wip:` commit!
                    self.assertEqual(run_git(repo, "rev-parse", "HEAD"), cur)
                    self.assertEqual(run_git(repo, "status", "--porcelain"), "")

    def test_redteam_nested_git_clean_spawn_fail_gov_glob_skip_worktree_and_pending_ref_prune(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            base = commit_files(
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
                f'"{sys.executable}" -B -c '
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
            # Explicitly discard p_nest's pending ref before verifying spawn_failed emits no ref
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
            # Build a shard whose content already matches HEAD after another commit landed on pre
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
                f'"{sys.executable}" -B -c '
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
            # Also add a 160000 gitlink commit on a separate branch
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
                f'"{sys.executable}" -B -c "import sys; sys.exit(1)"',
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
                f'"{sys.executable}" -B -c "import sys; sys.exit(1)"',
                "--json",
            )
            self.assertEqual(p_ok1.returncode, 0, p_ok1.stdout + p_ok1.stderr)
            tok_ok = json.loads(p_ok1.stdout)["confirm_token"]

            # A failed retry (unexpected exit 0) MUST NOT clobber `tok_ok`
            p_bad_retry = run_ctl(
                repo,
                "merge-wave",
                "--wave",
                "red",
                "--manifest",
                str(m_multi),
                "--test-cmd",
                f'"{sys.executable}" -B -c "import sys; sys.exit(0)"',
                "--json",
            )
            self.assertEqual(p_bad_retry.returncode, 2)
            # Explicit rollback-wave MUST prune the 2-shard pending ref cleanly
            p_rb2 = run_ctl(repo, "rollback-wave", "--pre-wave", landed2, "--json")
            self.assertEqual(p_rb2.returncode, 0, p_rb2.stdout + p_rb2.stderr)
            self.assertEqual(run_git(repo, "for-each-ref", "--format=%(refname)", "refs/kratos/red-pending/"), "")
            # Confirm old token is now properly invalidated after explicit rollback
            p_after = run_ctl(
                repo, "merge-wave", "--wave", "red", "--manifest", str(m_multi), "--confirm-token", tok_ok, "--json"
            )
            self.assertEqual(p_after.returncode, 2)

    def test_merge_wave_collect_all_lint_reports_all_failures_and_skips_tests(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            pre = commit_files(repo, {".gitignore": ".work/\n", "src/a.py": "x = 1\n"}, "base")
            s1 = make_shard_commit(repo, pre, "s1", {"src/a.py": "x = 2\n"}, "s1")
            test_marker = root / "test_ran.txt"

            cmd_fail1 = f'"{sys.executable}" -B -c "import sys; print(\'LINT_ERR_1\'); sys.exit(1)"'
            cmd_ok2 = f'"{sys.executable}" -B -c "print(\'LINT_OK_2\')"'
            cmd_fail3 = f'"{sys.executable}" -B -c "import sys; print(\'LINT_ERR_3\'); sys.exit(1)"'
            cmd_test = (
                f'"{sys.executable}" -B -c '
                f'"import pathlib; pathlib.Path(r\'{test_marker}\').write_text(\'ran\')"'
            )

            # 1. Manifest collect_all_lint=true runs all 3 lint_cmds, skips test_cmds, never commits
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

            # 2. CLI --collect-all-lint works on RED_WAVE Run 1 without emitting confirm_token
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

            # 3. Invalid non-bool collect_all_lint in manifest exits 1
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

    def test_preflight_streaming_green_red_locks_no_gitignore_and_sigkill_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            # Intentionally OMIT `.work/` from `.gitignore` to verify preflight-inflight.json never triggers
            # false-positive DIRTY_WORKTREE inside analyze_scope!
            base = commit_files(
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

            # Create shard commits before RED_WAVE writes untracked `.work/integrator/` files
            s_other_red = make_shard_commit(repo, pre, "r_other", {"tests/test_b.py": "assert False\n"}, "red b")
            s_a = make_shard_commit(repo, pre, "coder-a", {"src/a.py": "def fa(): return 42\n"}, "impl a")
            s_tamper = make_shard_commit(
                repo, pre, "tamper", {"tests/test_a.py": "assert True\n"}, "tamper lock"
            )

            # Pin a pending red ref at pre to prove preflight NEVER prunes pending red refs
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
                f'"{sys.executable}" -B -c "import sys; sys.exit(1)"',
                "--json",
            )
            self.assertEqual(p_r1.returncode, 0, p_r1.stdout + p_r1.stderr)
            pending_before = run_git(repo, "for-each-ref", "--format=%(refname)", "refs/kratos/red-pending/")
            self.assertTrue(pending_before)

            # 1. Early shard A arrives while shard B is still coding -> preflight --wave green passes without committing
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
                f'"{sys.executable}" -B -c "import ast; ast.parse(open(\'src/a.py\').read())"',
                "--test-cmd",
                f'"{sys.executable}" -B tests/test_a.py',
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

            # 2. Preflight collects ALL lint failures by default and skips test_cmds
            cmd_f1 = f'"{sys.executable}" -B -c "import sys; sys.exit(1)"'
            cmd_f2 = f'"{sys.executable}" -B -c "import sys; sys.exit(2)"'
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
                f'"{sys.executable}" -B -c "print(1)"',
                "--json",
            )
            self.assertEqual(p_pf_fail.returncode, 2, p_pf_fail.stdout + p_pf_fail.stderr)
            d_pff = json.loads(p_pf_fail.stdout)
            self.assertEqual(len(d_pff["checks"]), 2)
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)

            # 3. Preflight catches locked-test tampering cleanly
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

            # 4. Preflight --wave red verifies non-zero failure without emitting token or pinning extra refs
            p_pfr = run_ctl(
                repo,
                "preflight",
                "--wave",
                "red",
                "--manifest",
                str(m_r),
                "--test-cmd",
                f'"{sys.executable}" -B -c "import sys; sys.exit(1)"',
                "--json",
            )
            self.assertEqual(p_pfr.returncode, 0, p_pfr.stdout + p_pfr.stderr)
            d_pfr = json.loads(p_pfr.stdout)
            self.assertEqual(d_pfr["status"], "PREFLIGHT_PASS")
            self.assertNotIn("confirm_token", d_pfr)

            # Unexpected exit 0 on preflight --wave red -> BOUNCE
            p_pfr0 = run_ctl(
                repo,
                "preflight",
                "--wave",
                "red",
                "--manifest",
                str(m_r),
                "--test-cmd",
                f'"{sys.executable}" -B -c "import sys; sys.exit(0)"',
                "--json",
            )
            self.assertEqual(p_pfr0.returncode, 2)

            # 5. Simulated SIGKILL mid-preflight leaves preflight-inflight.json + detached HEAD -> blocks
            #    subsequent preflight/merge-wave and recovers cleanly via rollback-wave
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

    def test_redteam_c1_c2_h1_h2_h3_m1_m2_wave_hardening(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            # No `.gitignore` (tests H3 asymmetry + `.work/recon.md` coexistence)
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
                f'"{sys.executable}" -B -c "'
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
                f'"{sys.executable}" -B -c "'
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
            h2_cmd = f'"{sys.executable}" -B -c "import shutil; shutil.rmtree(\'.work\', ignore_errors=True)"'
            p_h2 = run_ctl(
                repo, "preflight", "--wave", "green", "--manifest", str(m_good), "--test-cmd", h2_cmd, "--json"
            )
            self.assertEqual(p_h2.returncode, 0, p_h2.stdout + p_h2.stderr)
            self.assertEqual(run_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), orig_branch)
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)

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
                        "test_cmds": [f'"{sys.executable}" -B -c "import sys; sys.exit(1)"'],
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
                f'"{sys.executable}" -B -c "print(\'lint ok\')"',
                "--json",
            )
            self.assertEqual(p_r1.returncode, 0, p_r1.stdout + p_r1.stderr)
            tok = json.loads(p_r1.stdout)["confirm_token"]

            # Simulate interrupted preflight and recover via rollback-wave -> must preserve red-pending ref!
            run_git(repo, "checkout", "--detach", pre)
            pf_inf = repo / ".work" / "integrator" / "preflight-inflight.json"
            pf_inf.write_text(
                json.dumps({"action": "preflight", "wave": "green", "pre_wave": pre, "orig_branch": orig_branch}),
                encoding="utf-8",
            )
            p_m1_rb = run_ctl(repo, "rollback-wave", "--pre-wave", pre, "--json")
            self.assertEqual(p_m1_rb.returncode, 0, p_m1_rb.stdout + p_m1_rb.stderr)
            self.assertTrue(run_git(repo, "for-each-ref", "--format=%(refname)", "refs/kratos/red-pending/"))

            # Step 2 omitting CLI --lint-cmd succeeds cleanly (M2)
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
                f'"{sys.executable}" -B tests/test_a.py',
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
                f'"{sys.executable}" -B tests/test_a.py',
                "--message",
                "feat: impl a",
                "--json",
            )
            self.assertEqual(p_h3_mw.returncode, 0, p_h3_mw.stdout + p_h3_mw.stderr)
            self.assertEqual(run_git(repo, "rev-parse", "--abbrev-ref", "HEAD"), orig_branch)
            self.assertFalse((repo / ".work" / "integrator" / "wave-inflight.json").exists())

    def test_redteam_round2_hardening_same_name_tag_checkout_hijack_cas_preserve_and_corrupt_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            commit_files(repo, {".gitignore": ".work/\n", "src/a.py": "x = 1\n"}, "base")
            run_git(repo, "checkout", "-b", "feat/v1")
            pre = run_git(repo, "rev-parse", "HEAD")
            # 1. Same-name tag `refs/tags/feat/v1` colliding with `refs/heads/feat/v1`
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
                f'"{sys.executable}" -B -c "import sys; sys.exit(1)"',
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

            # 2. Gate command running `git checkout -B hijack` MUST BOUNCE and restore `refs/heads/feat/v1`
            hijack_cmd = f'"{sys.executable}" -B -c "import subprocess; subprocess.run([\'git\', \'checkout\', \'-B\', \'hijack\'], check=True)"'
            p_hj = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_g), "--test-cmd", hijack_cmd, "--json")
            self.assertEqual(p_hj.returncode, 2, p_hj.stdout + p_hj.stderr)
            self.assertEqual(run_git(repo, "symbolic-ref", "HEAD"), "refs/heads/feat/v1")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre2)

            # 3. Gate command deleting active branch (`git branch -D feat/v1`) MUST BOUNCE and restore branch without deadlock
            del_cmd = f'"{sys.executable}" -B -c "import subprocess; subprocess.run([\'git\', \'branch\', \'-D\', \'feat/v1\'], check=True)"'
            p_del = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_g), "--test-cmd", del_cmd, "--json")
            self.assertEqual(p_del.returncode, 2, p_del.stdout + p_del.stderr)
            self.assertEqual(run_git(repo, "symbolic-ref", "HEAD"), "refs/heads/feat/v1")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre2)

            # 4. Concurrent commit advancing `refs/heads/feat/v1` during gate -> MUST BOUNCE AND PRESERVE concurrent commit!
            conc_sha = make_shard_commit(repo, pre2, "conc", {"src/conc.py": "c = 9\n"}, "concurrent commit")
            adv_cmd = (
                f'"{sys.executable}" -B -c '
                f'"import subprocess; subprocess.run([\'git\', \'update-ref\', \'refs/heads/feat/v1\', \'{conc_sha}\'], check=True)"'
            )
            p_conc = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_g), "--test-cmd", adv_cmd, "--json")
            self.assertEqual(p_conc.returncode, 2, p_conc.stdout + p_conc.stderr)
            self.assertEqual(run_git(repo, "symbolic-ref", "HEAD"), "refs/heads/feat/v1")
            self.assertEqual(run_git(repo, "rev-parse", "refs/heads/feat/v1"), conc_sha)
            # Reset back to pre2 and verify normal merge-wave green keeps refs/heads/feat/v1 attached despite tag
            run_git(repo, "reset", "--hard", pre2)
            p_ok = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_g), "--message", "feat: v1", "--json")
            self.assertEqual(p_ok.returncode, 0, p_ok.stdout + p_ok.stderr)
            self.assertEqual(run_git(repo, "symbolic-ref", "HEAD"), "refs/heads/feat/v1")

            # 5. Corrupt non-dict JSON `[]` in wave-inflight.json -> BLOCKED (exit 2, no AttributeError) & rollback recovers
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

    def test_redteam_r2_h1_h2_h3_h4_m1_hardening(self) -> None:
        """Round-2 Red-Team regression: H1 branch-drift & red integrity, H2 inflight tamper & .work/ governance,
        H3 status.showUntrackedFiles=no, H4 commit.gpgsign=true, M1 RED Step 2 pending_ref + CAS."""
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

            # H1a: gate mutating orig_branch via `git branch -f` MUST NEVER return 0 or claim clean rollback / HEAD_UNCHANGED
            drift_cmd_0 = (
                f'"{sys.executable}" -B -c '
                f'"import subprocess; subprocess.run([\'git\', \'branch\', \'-f\', \'{orig_branch}\', \'{evil}\'], check=True)"'
            )
            drift_cmd_1 = (
                f'"{sys.executable}" -B -c '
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

            # H1b: preflight --wave red with tracked edit + `git checkout -b hijacked` + exit 1 MUST BOUNCE (never PREFLIGHT_PASS)
            hijack_red_cmd = (
                f'"{sys.executable}" -B -c '
                '"import pathlib, subprocess, sys; pathlib.Path(\'src/a.py\').write_text(\'CORRUPT\'); '
                'subprocess.run([\'git\', \'checkout\', \'-b\', \'hijacked\'], check=True); sys.exit(1)"'
            )
            p_hred = run_ctl(repo, "preflight", "--wave", "red", "--manifest", str(m_red), "--test-cmd", hijack_red_cmd, "--json")
            self.assertEqual(p_hred.returncode, 2, p_hred.stdout + p_hred.stderr)
            self.assertEqual(json.loads(p_hred.stdout)["status"], "BOUNCE")
            self.assertEqual(run_git(repo, "symbolic-ref", "HEAD"), f"refs/heads/{orig_branch}")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)
            self.assertEqual((repo / "src" / "a.py").read_text(encoding="utf-8"), "x = 1\n")
            run_git(repo, "branch", "-D", "hijacked")

            # H2a: gate tampering `wave-inflight.json` MUST NOT crash `finally: rollback_wave` or strand detached wip
            tamper_inf_cmd = (
                f'"{sys.executable}" -B -c '
                f'"import json, pathlib, sys; pathlib.Path(\'.work/integrator/wave-inflight.json\').write_text('
                f'json.dumps({{\'pre_wave\': \'{evil}\', \'orig_branch_ref\': \'refs/heads/{orig_branch}\'}})); sys.exit(1)"'
            )
            p_tinf = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_green), "--test-cmd", tamper_inf_cmd, "--json")
            self.assertEqual(p_tinf.returncode, 2, p_tinf.stdout + p_tinf.stderr)
            self.assertEqual(run_git(repo, "symbolic-ref", "HEAD"), f"refs/heads/{orig_branch}")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)
            self.assertFalse((repo / ".work" / "integrator" / "wave-inflight.json").exists())

            # H2b: detached-at-entry wave with gate injecting orig_branch_ref into wave-inflight.json MUST stay detached
            run_git(repo, "checkout", "--detach", pre)
            p_det_inf = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_green), "--test-cmd", tamper_inf_cmd, "--json")
            self.assertEqual(p_det_inf.returncode, 2, p_det_inf.stdout + p_det_inf.stderr)
            sym_det = subprocess.run(["git", "symbolic-ref", "-q", "HEAD"], cwd=repo, capture_output=True, text=True)
            self.assertNotEqual(sym_det.returncode, 0, "detached-at-entry rollback must NOT attach to injected branch")
            self.assertEqual(run_git(repo, "rev-parse", "HEAD"), pre)
            run_git(repo, "checkout", orig_branch)

            # H2c: shard committing `.work/integrator/red-inflight.json` even with allow ["**"] MUST BOUNCE as GOVERNANCE_FILE_TOUCHED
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

            # H3: status.showUntrackedFiles=no MUST still block on pre-existing untracked files (no wipe) & catch post_dirty
            run_git(repo, "config", "status.showUntrackedFiles", "no")
            precious = repo / "precious_untracked.txt"
            precious.write_text("do not wipe\n", encoding="utf-8")
            p_h3_pre = run_ctl(repo, "preflight", "--wave", "green", "--manifest", str(m_green), "--json")
            self.assertEqual(p_h3_pre.returncode, 2, p_h3_pre.stdout + p_h3_pre.stderr)
            self.assertEqual(json.loads(p_h3_pre.stdout)["status"], "BLOCKED")
            self.assertTrue(precious.is_file(), "pre-existing untracked file must survive")
            precious.unlink()

            leak_cmd = f'"{sys.executable}" -B -c "import pathlib; pathlib.Path(\'leaked.txt\').write_text(\'dirty\')"'
            p_h3_leak = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_green), "--test-cmd", leak_cmd, "--json")
            self.assertEqual(p_h3_leak.returncode, 2, p_h3_leak.stdout + p_h3_leak.stderr)
            self.assertEqual(json.loads(p_h3_leak.stdout)["status"], "BOUNCE")
            self.assertFalse((repo / "leaked.txt").exists())
            run_git(repo, "config", "--unset", "status.showUntrackedFiles")

            # H4 + M1: commit.gpgsign=true with broken gpg.program MUST still pass wip & commit-tree,
            # and RED_WAVE Step 2 MUST reject tampered receipt["pending_ref"] without deleting unrelated branches.
            run_git(repo, "config", "commit.gpgsign", "true")
            run_git(repo, "config", "gpg.program", "nonexistent-gpg-binary-xyz")
            run_git(repo, "branch", "important-branch", pre)

            red_fail_cmd = f'"{sys.executable}" -B -c "import sys; sys.exit(1)"'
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

            # Restore receipt and verify Step 2 PASSes under commit.gpgsign=true
            receipt_p.write_text(json.dumps(rec_orig), encoding="utf-8")
            p_r2_ok = run_ctl(
                repo, "merge-wave", "--wave", "red", "--manifest", str(m_red), "--confirm-token", tok, "--message", "red", "--json"
            )
            self.assertEqual(p_r2_ok.returncode, 0, p_r2_ok.stdout + p_r2_ok.stderr)
            self.assertEqual(json.loads(p_r2_ok.stdout)["status"], "PASS")

            # Also verify merge-wave green PASSes under commit.gpgsign=true (reuse pre-built s_green on pre)
            run_git(repo, "reset", "--hard", pre)
            p_g2 = run_ctl(repo, "merge-wave", "--wave", "green", "--manifest", str(m_green), "--message", "green", "--json")
            self.assertEqual(p_g2.returncode, 0, p_g2.stdout + p_g2.stderr)
            self.assertEqual(json.loads(p_g2.stdout)["status"], "PASS")


if __name__ == "__main__":
    unittest.main()
