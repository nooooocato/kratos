#!/usr/bin/env python3
"""Unit & red-team tests for `kratos_ctl.py salvage` and `.work/` verify_scope hygiene."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

from git_fixture import commit_files, init_repo, run_ctl, run_git, run_scope


class KratosCtlSalvageTests(unittest.TestCase):
    def test_salvage_works_with_and_without_work_in_gitignore_and_from_subdir(self) -> None:
        """P0-1 & P1-1: works identically whether `.work/` is gitignored or not, even invoked from subdir."""
        for gitignore_work in (True, False):
            with self.subTest(gitignore_work=gitignore_work), tempfile.TemporaryDirectory() as td:
                repo = Path(td)
                init_repo(repo)
                base_files = {
                    "src/app.py": "print('v1')\n",
                    "src/old.py": "legacy = 1\n",
                    "src/keep.py": "ok = True\n",
                }
                if gitignore_work:
                    base_files[".gitignore"] = ".work/\n"
                base = commit_files(repo, base_files, "base")

                # Pre-existing .work sibling artifacts & morning digest MUST survive untouched
                digest = repo / ".work" / "morning-digest.md"
                digest.parent.mkdir(parents=True, exist_ok=True)
                digest.write_text("# Morning Digest\n", encoding="utf-8")
                sib = repo / ".work" / "other_track" / "note.txt"
                sib.parent.mkdir(parents=True, exist_ok=True)
                sib.write_text("keep sibling\n", encoding="utf-8")

                # Mix of modified tracked, staged deletion, 0-byte file, binary blob, spaces/UTF-8 untracked
                (repo / "src" / "app.py").write_text("print('v2')\n", encoding="utf-8")
                run_git(repo, "rm", "src/old.py")
                (repo / "pkg").mkdir()
                (repo / "pkg" / "__init__.py").write_bytes(b"")
                bin_bytes = b"\x89PNG\r\n\x1a\n\x00\x01\xff\xfe"
                (repo / "pkg" / "blob.bin").write_bytes(bin_bytes)
                (repo / "src" / "新 文件.txt").write_text("你好\n", encoding="utf-8")

                # Invoke from nested subdir (`--repo src`) to prove zero CWD drift data loss
                p = run_ctl(repo / "src", "salvage", "--track", "auth_20261230", "--json")
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                data = json.loads(p.stdout)
                self.assertEqual(data["status"], "SALVAGED")
                self.assertEqual(data["base_head"], base[:7])
                self.assertEqual(data["patch_path"], ".work/auth_20261230/salvage.patch")
                self.assertTrue(data["apply_check_ok"])
                self.assertGreater(data["patch_bytes"], 0)

                # Tree is clean outside .work/, sibling .work files survived
                self.assertEqual((repo / "src" / "app.py").read_text(encoding="utf-8"), "print('v1')\n")
                self.assertTrue((repo / "src" / "old.py").is_file())
                self.assertFalse((repo / "pkg" / "blob.bin").exists())
                self.assertFalse((repo / "pkg").exists())
                self.assertFalse((repo / "src" / "新 文件.txt").exists())
                self.assertEqual(digest.read_text(encoding="utf-8"), "# Morning Digest\n")
                self.assertEqual(sib.read_text(encoding="utf-8"), "keep sibling\n")

                # P0-1 part 2: verify_scope MUST NOT false-alarm DIRTY_WORKTREE on untracked `.work/`
                sc = run_scope(repo, "--base", base, "--json")
                self.assertEqual(sc.returncode, 0, sc.stdout + sc.stderr)
                self.assertNotIn("DIRTY_WORKTREE", {f["type"] for f in json.loads(sc.stdout)["red_flags"]})

                # Round-trip git apply restores every tracked/untracked/binary/0-byte/deleted edit faithfully
                run_git(repo, "apply", ".work/auth_20261230/salvage.patch")
                self.assertEqual((repo / "src" / "app.py").read_text(encoding="utf-8"), "print('v2')\n")
                self.assertFalse((repo / "src" / "old.py").exists())
                self.assertEqual((repo / "pkg" / "__init__.py").read_bytes(), b"")
                self.assertEqual((repo / "pkg" / "blob.bin").read_bytes(), bin_bytes)
                self.assertEqual((repo / "src" / "新 文件.txt").read_text(encoding="utf-8"), "你好\n")

    def test_salvage_clean_preserves_r1_patch_and_r2_rotates_to_prev_patch(self) -> None:
        """P1-1: R2 clean salvage must NOT overwrite R1 patch with 0 bytes; R2 dirty rotates to salvage.prev.patch."""
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_files(repo, {".gitignore": ".work/\n", "a.py": "x = 1\n"}, "init")

            # Round 1 salvage
            (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
            p1 = run_ctl(repo, "salvage", "--track", "t1", "--json")
            self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
            r1_bytes = (repo / ".work" / "t1" / "salvage.patch").read_bytes()
            self.assertGreater(len(r1_bytes), 0)

            # Round 2 runs on clean tree (e.g. hit 240K during exploration) -> CLEAN, R1 patch preserved!
            p_clean = run_ctl(repo, "salvage", "--track", "t1", "--json")
            self.assertEqual(p_clean.returncode, 0, p_clean.stdout + p_clean.stderr)
            self.assertEqual(json.loads(p_clean.stdout)["status"], "CLEAN")
            self.assertEqual((repo / ".work" / "t1" / "salvage.patch").read_bytes(), r1_bytes)

            # Round 2 dirty salvage -> rotates R1 into salvage.prev.patch without loss
            (repo / "a.py").write_text("x = 3\n", encoding="utf-8")
            p2 = run_ctl(repo, "salvage", "--track", "t1", "--json")
            self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
            d2 = json.loads(p2.stdout)
            self.assertEqual(d2["status"], "SALVAGED")
            self.assertEqual(d2["prev_patch_path"], ".work/t1/salvage.prev.patch")
            self.assertEqual((repo / ".work" / "t1" / "salvage.prev.patch").read_bytes(), r1_bytes)
            self.assertIn(b"x = 3", (repo / ".work" / "t1" / "salvage.patch").read_bytes())

    def test_salvage_blocks_red_lock_embedded_repo_hidden_flag_and_bad_track_ids(self) -> None:
        """P1-1 security: [red_lock], embedded git repo, hidden index flag, and bad track IDs fail safely."""
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_files(repo, {".gitignore": ".work/\n", "src/a.py": "a = 1\n"}, "init")
            red_sha = commit_files(repo, {"tests/test_lock.py": "assert True\n"}, "red test")
            commit_files(
                repo,
                {"kratos/tracks/t1/plan.md": f"# Plan\n- [red_lock: {red_sha[:7]}]\n"},
                "lock plan",
            )

            # 1. Bad/literal/traversal/reserved --track IDs -> exit 1 before touching git
            for bad_id in ("<track_id>", "../escape", "a/b", "CON", "aux.txt", "bad space", "t1."):
                pb = run_ctl(repo, "salvage", "--track", bad_id)
                self.assertEqual(pb.returncode, 1, (bad_id, pb.stdout, pb.stderr))

            # 2. Touching [red_lock] file -> exit 2 BLOCKED, worktree & index untouched, no patch created
            (repo / "tests" / "test_lock.py").write_text("assert False\n", encoding="utf-8")
            (repo / "src" / "new_untracked.py").write_text("u = 1\n", encoding="utf-8")
            pl = run_ctl(repo, "salvage", "--track", "t1", "--locks-from-plan", "kratos/tracks/t1/plan.md", "--json")
            self.assertEqual(pl.returncode, 2, pl.stdout + pl.stderr)
            dl = json.loads(pl.stdout)
            self.assertEqual(dl["status"], "BLOCKED")
            self.assertIn("tests/test_lock.py", dl["locked_files"])
            self.assertFalse((repo / ".work" / "t1" / "salvage.patch").exists())
            # Real git index must NOT have ghost `-N` entries!
            self.assertIn("?? src/new_untracked.py", run_git(repo, "status", "--porcelain"))
            # Restore locked test & remove untracked
            run_git(repo, "checkout", "HEAD", "--", "tests/test_lock.py")
            (repo / "src" / "new_untracked.py").unlink()

            # 3. Embedded git repository outside .work/ -> exit 2 BLOCKED (never staged or deleted!)
            sub = repo / "vendor_sub"
            sub.mkdir()
            init_repo(sub)
            commit_files(sub, {"x.txt": "nested\n"}, "nested")
            pe = run_ctl(repo, "salvage", "--track", "t1", "--json")
            self.assertEqual(pe.returncode, 2, pe.stdout + pe.stderr)
            self.assertEqual(json.loads(pe.stdout)["status"], "BLOCKED")
            self.assertTrue((sub / "x.txt").is_file())

    def test_redteam_r2_staged_work_rm_cached_staged_divergence_readonly_case_lock_and_worktree_scope(self) -> None:
        """Round-2 Red P0-1, P0-2, P1-1, P1-2, P2-1, P2-2 regressions."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            init_repo(repo)
            commit_files(repo, {"src/app.py": "v1\n", "src/other.py": "o1\n"}, "base")

            # 1. [P0-1] Staged `.work/` (repo without .gitignore + `git add .`) MUST NOT delete salvage.patch or morning-digest!
            digest = repo / ".work" / "morning-digest.md"
            digest.parent.mkdir(parents=True, exist_ok=True)
            digest.write_text("# Digest\n", encoding="utf-8")
            (repo / "src" / "app.py").write_text("v2\n", encoding="utf-8")
            self.assertEqual(run_ctl(repo, "salvage", "--track", "t1").returncode, 0)
            (repo / "src" / "app.py").write_text("v3_precious\n", encoding="utf-8")
            run_git(repo, "add", ".")
            p_st = run_ctl(repo, "salvage", "--track", "t1", "--json")
            self.assertEqual(p_st.returncode, 0, p_st.stdout + p_st.stderr)
            d_st = json.loads(p_st.stdout)
            self.assertEqual(d_st["status"], "SALVAGED")
            self.assertTrue(d_st["apply_check_ok"])
            self.assertTrue(digest.is_file())
            self.assertIn(b"v3_precious", (repo / ".work" / "t1" / "salvage.patch").read_bytes())

            # 2. [P2-2] verify_scope --worktree MUST ignore untracked `.work/` even without `.gitignore`!
            (repo / "src" / "app.py").write_text("v4 # TODO_FORBIDDEN\n", encoding="utf-8")
            self.assertEqual(run_ctl(repo, "salvage", "--track", "t1").returncode, 0)
            sc_wt = run_scope(repo, "--worktree", "--guard", "TODO_FORBIDDEN", "--json")
            self.assertEqual(sc_wt.returncode, 0, sc_wt.stdout + sc_wt.stderr)
            self.assertEqual(json.loads(sc_wt.stdout)["red_flags"], [])

            # 3. [P1-1] `git rm --cached src/app.py` MUST NOT leave `D src/app.py` after reset!
            run_git(repo, "rm", "--cached", "src/app.py")
            (repo / "src" / "app.py").write_text("v5_mod\n", encoding="utf-8")
            p_rmc = run_ctl(repo, "salvage", "--track", "t_rmc", "--json")
            self.assertEqual(p_rmc.returncode, 0, p_rmc.stdout + p_rmc.stderr)
            self.assertTrue((repo / "src" / "app.py").is_file())
            self.assertEqual((repo / "src" / "app.py").read_text(encoding="utf-8"), "v1\n")
            self.assertTrue(json.loads(p_rmc.stdout)["apply_check_ok"])

            # 4. [P1-1] Staged-only edit reverted on disk -> captures staged diff cleanly (no 0-byte crash)
            (repo / "src" / "app.py").write_text("v_staged\n", encoding="utf-8")
            run_git(repo, "add", "src/app.py")
            (repo / "src" / "app.py").write_text("v1\n", encoding="utf-8")
            p_rev = run_ctl(repo, "salvage", "--track", "t_rev", "--json")
            self.assertEqual(p_rev.returncode, 0, p_rev.stdout + p_rev.stderr)
            self.assertIn(b"v_staged", (repo / ".work" / "t_rev" / "salvage.patch").read_bytes())

            # 5. [P1-1] Staged new file deleted on disk + other worktree edit -> saves salvage.index.patch (zero loss)
            (repo / "src" / "staged_only.py").write_text("secret = 42\n", encoding="utf-8")
            run_git(repo, "add", "src/staged_only.py")
            (repo / "src" / "staged_only.py").unlink()
            (repo / "src" / "other.py").write_text("o2\n", encoding="utf-8")
            p_div = run_ctl(repo, "salvage", "--track", "t_div", "--json")
            self.assertEqual(p_div.returncode, 0, p_div.stdout + p_div.stderr)
            d_div = json.loads(p_div.stdout)
            self.assertEqual(d_div.get("index_patch_path"), ".work/t_div/salvage.index.patch")
            self.assertIn(b"secret = 42", (repo / ".work" / "t_div" / "salvage.index.patch").read_bytes())

            # 6. [P2-1] Read-only untracked file on Windows unlinks cleanly without PermissionError
            ro_file = repo / "src" / "readonly_new.txt"
            ro_file.write_text("ro\n", encoding="utf-8")
            os.chmod(ro_file, stat.S_IREAD)
            p_ro = run_ctl(repo, "salvage", "--track", "t_ro", "--json")
            self.assertEqual(p_ro.returncode, 0, p_ro.stdout + p_ro.stderr)
            self.assertFalse(ro_file.exists())

            # 7. [P1-2] Case-insensitive [red_lock] check on Windows (`Tests/Test_Lock.py` vs `tests/test_lock.py`)
            red_sha = commit_files(repo, {"tests/test_lock.py": "assert True\n"}, "red lock")
            if os.name == "nt":
                run_git(repo, "rm", "tests/test_lock.py")
                run_git(repo, "commit", "-m", "drop lower")
                (repo / "Tests").mkdir(exist_ok=True)
                (repo / "Tests" / "Test_Lock.py").write_text("assert False\n", encoding="utf-8")
                p_ci = run_ctl(repo, "salvage", "--track", "t_ci", "--locked-from", red_sha, "--json")
                self.assertEqual(p_ci.returncode, 2, p_ci.stdout + p_ci.stderr)
                self.assertEqual(json.loads(p_ci.stdout)["status"], "BLOCKED")
                (repo / "Tests" / "Test_Lock.py").unlink()

            # 8. [P0-1] Tracked `.work/` in HEAD MUST block (exit 2)
            repo_tw = root / "repo_tw"
            repo_tw.mkdir()
            init_repo(repo_tw)
            commit_files(repo_tw, {".work/t1/salvage.patch": "old\n", "a.py": "1\n"}, "tracked work")
            (repo_tw / "a.py").write_text("2\n", encoding="utf-8")
            p_tw = run_ctl(repo_tw, "salvage", "--track", "t1", "--json")
            self.assertEqual(p_tw.returncode, 2, p_tw.stdout + p_tw.stderr)
            self.assertEqual(json.loads(p_tw.stdout)["status"], "BLOCKED")

            # 9. [P0-2] Windows NTFS junction escape in `.work` or untracked dir MUST block (exit 2) without deleting host files!
            if os.name == "nt":
                outside = root / "outside_host"
                outside.mkdir()
                victim = outside / "victim.txt"
                victim.write_text("do not delete\n", encoding="utf-8")

                repo_j = root / "repo_j"
                repo_j.mkdir()
                init_repo(repo_j)
                commit_files(repo_j, {"a.py": "1\n"}, "init")
                junc = repo_j / "ext_junc"
                mk = subprocess.run(["cmd", "/c", "mklink", "/J", str(junc), str(outside)], capture_output=True)
                if mk.returncode == 0:
                    try:
                        p_j = run_ctl(repo_j, "salvage", "--track", "t1", "--json")
                        self.assertEqual(p_j.returncode, 2, p_j.stdout + p_j.stderr)
                        self.assertTrue(victim.is_file(), "junction victim MUST NOT be deleted!")
                    finally:
                        subprocess.run(["cmd", "/c", "rmdir", str(junc)], capture_output=True)

                repo_jw = root / "repo_jw"
                repo_jw.mkdir()
                init_repo(repo_jw)
                commit_files(repo_jw, {"a.py": "1\n"}, "init")
                jw = repo_jw / ".work"
                mk2 = subprocess.run(["cmd", "/c", "mklink", "/J", str(jw), str(outside)], capture_output=True)
                if mk2.returncode == 0:
                    try:
                        (repo_jw / "a.py").write_text("2\n", encoding="utf-8")
                        p_jw = run_ctl(repo_jw, "salvage", "--track", "t1", "--json")
                        self.assertEqual(p_jw.returncode, 2, p_jw.stdout + p_jw.stderr)
                        self.assertFalse((outside / "t1").exists())
                        self.assertEqual((repo_jw / "a.py").read_text(encoding="utf-8"), "2\n")
                    finally:
                        subprocess.run(["cmd", "/c", "rmdir", str(jw)], capture_output=True)

    def test_redteam_r3_tracked_dir_junction_readonly_prev_patch_ignored_rm_cached_and_worktree_staged(self) -> None:
        """Round-3 Red P0-1, P0-2, P1-1, P1-2 regressions."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # 1. [R3 P0-2] Read-only salvage.prev.patch MUST NOT fail placement or lose worktree edits!
            repo_ro = root / "repo_ro_prev"
            repo_ro.mkdir()
            init_repo(repo_ro)
            commit_files(repo_ro, {".gitignore": ".work/\n", "tracked.py": "x = 1\n"}, "init")
            for val in ("x = 2\n", "x = 3\n"):
                (repo_ro / "tracked.py").write_text(val, encoding="utf-8")
                self.assertEqual(run_ctl(repo_ro, "salvage", "--track", "t1").returncode, 0)
            prev_p = repo_ro / ".work" / "t1" / "salvage.prev.patch"
            self.assertTrue(prev_p.is_file())
            os.chmod(prev_p, stat.S_IREAD)
            (repo_ro / "tracked.py").write_text("x = 4_PRECIOUS\n", encoding="utf-8")
            (repo_ro / "new_precious.py").write_text("y = 5_PRECIOUS\n", encoding="utf-8")
            p_r3 = run_ctl(repo_ro, "salvage", "--track", "t1", "--json")
            self.assertEqual(p_r3.returncode, 0, p_r3.stdout + p_r3.stderr)
            patch_bytes = (repo_ro / ".work" / "t1" / "salvage.patch").read_bytes()
            self.assertIn(b"x = 4_PRECIOUS", patch_bytes)
            self.assertIn(b"y = 5_PRECIOUS", patch_bytes)

            # 2. [R3 P1-1] `git rm --cached` on `.gitignore`-matched file MUST preserve live disk edits!
            repo_ig = root / "repo_ig"
            repo_ig.mkdir()
            init_repo(repo_ig)
            commit_files(repo_ig, {".gitignore": ".work/\n*.log\n"}, "ig")
            (repo_ig / "app.log").write_text("old\n", encoding="utf-8")
            run_git(repo_ig, "add", "-f", "app.log")
            run_git(repo_ig, "commit", "-m", "force log")
            run_git(repo_ig, "rm", "--cached", "app.log")
            (repo_ig / "app.log").write_text("NEW_UNCOMMITTED_LOG_DATA\n", encoding="utf-8")
            p_ig = run_ctl(repo_ig, "salvage", "--track", "t_ig", "--json")
            self.assertEqual(p_ig.returncode, 0, p_ig.stdout + p_ig.stderr)
            self.assertIn(b"NEW_UNCOMMITTED_LOG_DATA", (repo_ig / ".work" / "t_ig" / "salvage.patch").read_bytes())

            # 3. [R3 P1-2] verify_scope --worktree MUST catch staged-only `.work/` and staged `--guard` reverted on disk!
            repo_sc = root / "repo_sc"
            repo_sc.mkdir()
            init_repo(repo_sc)
            commit_files(repo_sc, {"tracked.py": "x = 1\n"}, "base")
            (repo_sc / ".work").mkdir()
            (repo_sc / ".work" / "staged_del.txt").write_text("BAD_TOKEN\n", encoding="utf-8")
            run_git(repo_sc, "add", ".work/staged_del.txt")
            (repo_sc / ".work" / "staged_del.txt").unlink()
            (repo_sc / "tracked.py").write_text("x = 1 # BAD_TOKEN\n", encoding="utf-8")
            run_git(repo_sc, "add", "tracked.py")
            (repo_sc / "tracked.py").write_text("x = 1\n", encoding="utf-8")
            sc_st = run_scope(repo_sc, "--worktree", "--guard", "BAD_TOKEN", "--json")
            self.assertEqual(sc_st.returncode, 2, sc_st.stdout + sc_st.stderr)
            sc_flags = json.loads(sc_st.stdout)["red_flags"]
            self.assertTrue(any(f["type"] == "GUARD_HIT" for f in sc_flags), sc_flags)

            # 4. [R3 P0-1] Tracked directory replaced by NTFS junction MUST block (exit 2) without overwriting external file!
            if os.name == "nt":
                out_dir = root / "out_tracked_junc"
                out_dir.mkdir()
                ext_file = out_dir / "sub.py"
                ext_file.write_text("EXTERNAL_JUNC_SECRET = 999\n", encoding="utf-8")
                repo_tj = root / "repo_tj"
                repo_tj.mkdir()
                init_repo(repo_tj)
                commit_files(repo_tj, {"pkg/sub.py": "orig = 1\n"}, "init")
                (repo_tj / "pkg" / "sub.py").unlink()
                (repo_tj / "pkg").rmdir()
                mk = subprocess.run(["cmd", "/c", "mklink", "/J", str(repo_tj / "pkg"), str(out_dir)], capture_output=True)
                if mk.returncode == 0:
                    try:
                        p_tj = run_ctl(repo_tj, "salvage", "--track", "t1", "--json")
                        self.assertEqual(p_tj.returncode, 2, p_tj.stdout + p_tj.stderr)
                        self.assertEqual(ext_file.read_text(encoding="utf-8"), "EXTERNAL_JUNC_SECRET = 999\n")
                        self.assertFalse((repo_tj / ".work" / "t1" / "salvage.patch").exists())
                    finally:
                        subprocess.run(["cmd", "/c", "rmdir", str(repo_tj / "pkg")], capture_output=True)


if __name__ == "__main__":
    unittest.main()
