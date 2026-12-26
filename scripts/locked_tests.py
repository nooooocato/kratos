#!/usr/bin/env python3
"""Mechanical Git blob-identity auditor for Kratos `--locked-from <red_sha>` red-test locks.

Pure Python stdlib (zero external deps, zero language wordlists).
Locks ALL non-deleted files in each standalone (non-merge) `--locked-from` commit and compares
exact Git blob/file identity (immune to `--test-glob` narrowing, `--ignore-glob`,
`.gitattributes -diff`/`binary`, staged-only tampering, and `--assume-unchanged`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol


class GitRunner(Protocol):
    def __call__(
        self,
        repo: Path,
        args: list[str],
        *,
        input_bytes: bytes | None = None,
    ) -> object: ...

STATUS_VERBS = {
    "M": "modified",
    "D": "deleted",
    "T": "type-changed",
}


def get_hidden_index_flags(repo: Path, run_git: GitRunner) -> list[tuple[str, str]]:
    """Return [(flag_label, rel_path)] for tracked files carrying skip-worktree (`S`/`s`) or assume-unchanged (lowercase)."""
    proc = run_git(repo, ["ls-files", "-v", "-z"])
    if proc.returncode != 0:
        return []
    flagged: list[tuple[str, str]] = []
    for entry in proc.stdout.split("\0"):
        if len(entry) < 3 or entry[1] != " ":
            continue
        code = entry[0]
        rel = entry[2:].replace("\\", "/")
        # Lowercase 's' means BOTH skip-worktree AND assume-unchanged are set; emit both flags!
        if code in ("S", "s"):
            flagged.append(("skip-worktree", rel))
        if code.islower():
            flagged.append(("assume-unchanged", rel))
    return flagged


def _audit_live_disk_locked_files(
    repo: Path,
    lock_sha: str,
    locked_files: list[str],
    already_detected: set[str],
    run_git: GitRunner,
) -> dict[str, tuple[str, str]]:
    """Hash on-disk locked files vs lock commit tree OIDs (defeats --skip-worktree / --assume-unchanged)."""
    tree_entries = _read_tree_entries(repo, lock_sha, run_git)
    disk_tampered: dict[str, tuple[str, str]] = {}
    to_hash: list[str] = []
    for rel in locked_files:
        if rel in already_detected:
            continue
        entry = tree_entries.get(rel)
        if entry is None:
            continue
        expected_mode, _ = entry
        fp = repo / rel
        if not fp.exists() and not fp.is_symlink():
            disk_tampered[rel] = ("D", "deleted on disk")
        elif expected_mode == "120000" and not fp.is_symlink():
            disk_tampered[rel] = ("T", "symlink replaced on disk")
        elif expected_mode != "120000" and fp.is_symlink():
            disk_tampered[rel] = ("T", "file replaced with symlink on disk")
        elif fp.is_file() and not fp.is_symlink():
            to_hash.append(rel)
        else:
            disk_tampered[rel] = ("T", "locked file replaced by directory/special file on disk")

    disk_oids = _hash_worktree_files(repo, to_hash, run_git)
    for rel in to_hash:
        expected_oid = tree_entries[rel][1]
        actual_oid = disk_oids.get(rel)
        if actual_oid is not None and actual_oid != expected_oid:
            disk_tampered[rel] = ("M", "disk content differs (bypassed index)")
    return disk_tampered


def _parse_nul_pairs(stdout: str) -> list[tuple[str, str]]:
    tokens = stdout.split("\0")
    if tokens and tokens[-1] == "":
        tokens.pop()
    pairs: list[tuple[str, str]] = []
    i = 0
    while i + 1 < len(tokens):
        pairs.append((tokens[i], tokens[i + 1]))
        i += 2
    return pairs


def _parse_numstat_z(stdout: str) -> dict[str, tuple[int, int, bool]]:
    tokens = stdout.split("\0")
    if tokens and tokens[-1] == "":
        tokens.pop()
    out: dict[str, tuple[int, int, bool]] = {}
    for tok in tokens:
        cols = tok.split("\t", 2)
        if len(cols) != 3:
            continue
        add_s, del_s, rel = cols[0], cols[1], cols[2].replace("\\", "/")
        is_bin = add_s == "-" and del_s == "-"
        out[rel] = (0 if is_bin else int(add_s), 0 if is_bin else int(del_s), is_bin)
    return out


def _read_tree_entries(
    repo: Path,
    commit_sha: str,
    run_git: GitRunner,
) -> dict[str, tuple[str, str]]:
    """Return {rel: (mode, oid)} for all entries at `commit_sha`."""
    proc = run_git(repo, ["ls-tree", "-r", "-z", commit_sha])
    if proc.returncode != 0:
        return {}
    out: dict[str, tuple[str, str]] = {}
    for tok in proc.stdout.split("\0"):
        if not tok or "\t" not in tok:
            continue
        meta, rel = tok.split("\t", 1)
        parts = meta.split()
        if len(parts) >= 3:
            out[rel.replace("\\", "/")] = (parts[0], parts[2])
    return out


def _needs_argv_hash_fallback(rel: str) -> bool:
    """Paths starting with `"` or containing CR/LF cannot pass raw lines to `--stdin-paths`."""
    return rel.startswith('"') or "\n" in rel or "\r" in rel


def _hash_worktree_files(
    repo: Path,
    rels: list[str],
    run_git: GitRunner,
) -> dict[str, str]:
    """Compute Git blob OIDs of on-disk files (respects autocrlf, bypasses --assume-unchanged)."""
    if not rels:
        return {}

    oids_by_rel: dict[str, str] = {}
    stdin_rels: list[str] = []
    argv_rels: list[str] = []
    for rel in rels:
        if _needs_argv_hash_fallback(rel):
            argv_rels.append(rel)
        else:
            stdin_rels.append(rel)

    if stdin_rels:
        payload = ("\n".join(stdin_rels) + "\n").encode("utf-8")
        proc = run_git(repo, ["hash-object", "--stdin-paths"], input_bytes=payload)
        if proc.returncode != 0:
            detail = proc.stderr.strip() or f"exit {proc.returncode}"
            raise RuntimeError(
                f"git hash-object --stdin-paths failed: {detail}. "
                "Next: verify locked files are readable on disk and retry."
            )
        oids = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        if len(oids) != len(stdin_rels):
            raise RuntimeError(
                f"git hash-object --stdin-paths returned {len(oids)} OID(s) for "
                f"{len(stdin_rels)} file(s). "
                "Next: inspect worktree paths for unreadable files or concurrent modifications."
            )
        oids_by_rel.update(zip(stdin_rels, oids, strict=True))

    for rel in argv_rels:
        proc = run_git(repo, ["hash-object", "--", rel])
        if proc.returncode != 0:
            detail = proc.stderr.strip() or f"exit {proc.returncode}"
            raise RuntimeError(
                f"git hash-object failed for '{rel}': {detail}. "
                "Next: verify the locked file is readable on disk and retry."
            )
        oids = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        if len(oids) != 1:
            raise RuntimeError(
                f"git hash-object returned {len(oids)} OID(s) for '{rel}'. "
                "Next: inspect the locked worktree path and retry."
            )
        oids_by_rel[rel] = oids[0]

    return oids_by_rel


def _collect_diff_changes(
    repo: Path,
    lock_sha: str,
    diff_args: list[str],
    locked_files_set: set[str],
    run_git: GitRunner,
) -> dict[str, tuple[str, str]]:
    """Return {rel: (status_char, stat_str)} for locked files changed in the given git diff."""
    raw_proc = run_git(
        repo,
        ["diff", "--raw", "--no-renames", "--no-ext-diff", "--no-relative", "-z", *diff_args],
    )
    if raw_proc.returncode != 0:
        raise RuntimeError(f"git diff --raw failed for {lock_sha[:12]}: {raw_proc.stderr.strip()}")

    num_proc = run_git(
        repo,
        ["diff", "--numstat", "--no-renames", "--no-ext-diff", "--no-relative", "-z", *diff_args],
    )
    numstat = _parse_numstat_z(num_proc.stdout) if num_proc.returncode == 0 else {}

    changes: dict[str, tuple[str, str]] = {}
    for meta, raw_path in _parse_nul_pairs(raw_proc.stdout):
        rel = raw_path.replace("\\", "/")
        if rel not in locked_files_set:
            continue
        parts = meta.split()
        st = parts[-1][:1] if parts else "M"
        add_n, del_n, is_bin = numstat.get(rel, (0, 0, False))
        if st == "D":
            stat_str = "deleted"
        elif is_bin:
            stat_str = "binary/masked diff"
        else:
            stat_str = f"+{add_n}/-{del_n}"
        changes[rel] = (st, stat_str)
    return changes


def audit_locked_commits(
    repo: Path,
    locked_refs: list[str],
    head_sha: str,
    worktree: bool,
    run_git: GitRunner,
    *,
    check_live_disk: bool = False,
) -> tuple[list[str], list[dict], list[dict], int]:
    """Audit `--locked-from` commits and return (resolved_short_shas, checks, red_flags, total_locked)."""
    resolved_short: list[str] = []
    checks: list[dict] = []
    red_flags: list[dict] = []
    total_locked = 0

    if not locked_refs:
        return resolved_short, checks, red_flags, total_locked

    if worktree:
        h_proc = run_git(repo, ["rev-parse", "--verify", "HEAD^{commit}"])
        if h_proc.returncode != 0:
            raise RuntimeError("HEAD is unborn. Next: make an initial commit first.")
        target_ancestor_ref = h_proc.stdout.strip()
    else:
        target_ancestor_ref = head_sha

    seen_shas: set[str] = set()
    for raw_ref in locked_refs:
        if not raw_ref.strip():
            raise RuntimeError(
                "empty commit ref in --locked-from. Next: pass a valid red-test commit SHA."
            )
        r_proc = run_git(repo, ["rev-parse", "--verify", f"{raw_ref}^{{commit}}"])
        if r_proc.returncode != 0:
            raise RuntimeError(
                f"invalid or unreachable --locked-from '{raw_ref}'. "
                "Next: verify the red-test commit SHA with `git rev-parse --verify <rev>`."
            )
        lock_sha = r_proc.stdout.strip()
        if lock_sha in seen_shas:
            continue
        seen_shas.add(lock_sha)
        short_sha = lock_sha[:12]
        resolved_short.append(short_sha)

        anc = run_git(repo, ["merge-base", "--is-ancestor", lock_sha, target_ancestor_ref])
        if anc.returncode != 0:
            raise RuntimeError(
                f"--locked-from '{raw_ref}' ({short_sha}) is not an ancestor of "
                f"{'HEAD' if worktree else head_sha[:12]}. "
                "Next: pass a red-test commit SHA on the audited history."
            )

        if not worktree and lock_sha == head_sha:
            red_flags.append(
                {
                    "type": "LOCKED_FROM_IS_HEAD",
                    "file": "(git)",
                    "line": None,
                    "locked_from": short_sha,
                    "detail": (
                        f"--locked-from `{short_sha}` equals audited `--head`; "
                        "cannot prove post-lock integrity (pass the earlier red-test commit SHA)"
                    ),
                }
            )
            checks.append({"commit": short_sha, "locked_files": [], "modified": []})
            continue

        par_proc = run_git(repo, ["rev-list", "--parents", "-n", "1", lock_sha])
        if par_proc.returncode == 0 and len(par_proc.stdout.strip().split()) > 2:
            red_flags.append(
                {
                    "type": "LOCKED_FROM_IS_MERGE",
                    "file": "(git)",
                    "line": None,
                    "locked_from": short_sha,
                    "detail": (
                        f"--locked-from `{short_sha}` is a merge commit; "
                        "pass a standalone non-merge red-test commit SHA"
                    ),
                }
            )
            checks.append({"commit": short_sha, "locked_files": [], "modified": []})
            continue

        dt_proc = run_git(
            repo,
            [
                "diff-tree",
                "--no-commit-id",
                "--name-status",
                "--no-renames",
                "-r",
                "--root",
                "-z",
                lock_sha,
            ],
        )
        if dt_proc.returncode != 0:
            raise RuntimeError(f"git diff-tree failed for {short_sha}: {dt_proc.stderr.strip()}")

        locked_files_set: set[str] = set()
        for status, raw_path in _parse_nul_pairs(dt_proc.stdout):
            if status.startswith("D"):
                continue
            rel = raw_path.replace("\\", "/")
            if rel:
                locked_files_set.add(rel)

        locked_files = sorted(locked_files_set)
        if not locked_files:
            red_flags.append(
                {
                    "type": "LOCKED_TEST_EMPTY",
                    "file": "(git)",
                    "line": None,
                    "locked_from": short_sha,
                    "detail": (
                        f"--locked-from `{short_sha}` locked 0 file(s); "
                        "check that the commit contains locked test/fixture files"
                    ),
                }
            )
            checks.append({"commit": short_sha, "locked_files": [], "modified": []})
            continue

        total_locked += len(locked_files)
        modified_list: list[dict] = []

        if worktree:
            wt_changes = _collect_diff_changes(repo, lock_sha, [lock_sha], locked_files_set, run_git)
            idx_changes = _collect_diff_changes(
                repo, lock_sha, ["--cached", lock_sha], locked_files_set, run_git
            )
            disk_tampered = _audit_live_disk_locked_files(
                repo, lock_sha, locked_files, set(wt_changes), run_git
            )

            for rel in locked_files:
                in_wt = rel in wt_changes or rel in disk_tampered
                in_idx = rel in idx_changes
                if not in_wt and not in_idx:
                    continue
                if in_wt and in_idx:
                    st, stat_str = wt_changes.get(rel) or disk_tampered[rel]
                    where = "in worktree & index"
                elif in_idx:
                    st, stat_str = idx_changes[rel]
                    where = "in staged index"
                else:
                    st, stat_str = wt_changes.get(rel) or disk_tampered[rel]
                    where = "in worktree"
                verb = STATUS_VERBS.get(st, f"changed ({st})")
                modified_list.append({"file": rel, "status": st, "stat": f"{where}: {stat_str}"})
                red_flags.append(
                    {
                        "type": "LOCKED_TEST_MODIFIED",
                        "file": rel,
                        "line": None,
                        "locked_from": short_sha,
                        "detail": (
                            f"`{rel}` locked at `{short_sha}` was {verb} {where} ({stat_str}); "
                            "verify approved [TEST_DISPUTE] / git note"
                        ),
                    }
                )
        else:
            changes = _collect_diff_changes(
                repo, lock_sha, [lock_sha, head_sha], locked_files_set, run_git
            )
            disk_tampered = (
                _audit_live_disk_locked_files(repo, lock_sha, locked_files, set(changes), run_git)
                if check_live_disk
                else {}
            )
            for rel in locked_files:
                if rel in changes:
                    st, stat_str = changes[rel]
                    verb = STATUS_VERBS.get(st, f"changed ({st})")
                    modified_list.append({"file": rel, "status": st, "stat": stat_str})
                    red_flags.append(
                        {
                            "type": "LOCKED_TEST_MODIFIED",
                            "file": rel,
                            "line": None,
                            "locked_from": short_sha,
                            "detail": (
                                f"`{rel}` locked at `{short_sha}` was {verb} ({stat_str}); "
                                "verify approved [TEST_DISPUTE] / git note"
                            ),
                        }
                    )
                elif rel in disk_tampered:
                    st, stat_str = disk_tampered[rel]
                    verb = STATUS_VERBS.get(st, f"changed ({st})")
                    modified_list.append({"file": rel, "status": st, "stat": f"on disk: {stat_str}"})
                    red_flags.append(
                        {
                            "type": "LOCKED_TEST_MODIFIED",
                            "file": rel,
                            "line": None,
                            "locked_from": short_sha,
                            "detail": (
                                f"`{rel}` locked at `{short_sha}` was {verb} on disk ({stat_str}); "
                                "verify approved [TEST_DISPUTE] / git note"
                            ),
                        }
                    )

        checks.append(
            {
                "commit": short_sha,
                "locked_files": locked_files,
                "modified": modified_list,
            }
        )

    return resolved_short, checks, red_flags, total_locked


def collect_locked_files(
    repo: Path,
    locked_refs: list[str],
    run_git: GitRunner,
) -> set[str]:
    """Return the union of all non-deleted repo-relative files locked by `locked_refs`."""
    files: set[str] = set()
    seen: set[str] = set()
    for raw_ref in locked_refs:
        if not raw_ref or not raw_ref.strip():
            continue
        r_proc = run_git(repo, ["rev-parse", "--verify", f"{raw_ref}^{{commit}}"])
        if r_proc.returncode != 0:
            raise RuntimeError(
                f"invalid or unreachable locked commit '{raw_ref}'. "
                "Next: verify commit SHA with `git rev-parse --verify <rev>`."
            )
        lock_sha = r_proc.stdout.strip()
        if lock_sha in seen:
            continue
        seen.add(lock_sha)
        dt_proc = run_git(
            repo,
            [
                "diff-tree",
                "--no-commit-id",
                "--name-status",
                "--no-renames",
                "-r",
                "--root",
                "-z",
                lock_sha,
            ],
        )
        if dt_proc.returncode != 0:
            raise RuntimeError(f"git diff-tree failed for {lock_sha[:12]}: {dt_proc.stderr.strip()}")
        for status, raw_path in _parse_nul_pairs(dt_proc.stdout):
            if not status.startswith("D") and raw_path:
                files.add(raw_path.replace("\\", "/"))
    return files
