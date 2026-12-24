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
    orig_branch = run_git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    run_git(repo, "checkout", "-b", branch, base_sha)
    sha = commit_files(repo, files, msg)
    run_git(repo, "checkout", orig_branch)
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


if __name__ == "__main__":
    unittest.main()
