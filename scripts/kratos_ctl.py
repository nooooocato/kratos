#!/usr/bin/env python3
"""Kratos Wave Controller (`kratos_ctl.py`): stateless single-lane Git merge & rollback CLI.

Pure Python stdlib + `git` CLI (zero external deps, zero language wordlists, zero Markdown writes).
Handles mechanical `/swarm` integrator Git wave operations safely across Windows/POSIX:
  - `merge-wave`     Pre-flight allowlist/governance/lock/overlap checks, sequential `--squash`,
                     isolated detached-worktree 2-step token-bound `red` verification, `verify_scope`
                     audit for `green`, command execution with tree-kill timeout, atomic commit or
                     clean rollback.
  - `rollback-wave`  Idempotent cross-OS reset to `<PRE_WAVE>`, `SQUASH_MSG` removal,
                     `git clean -fd -e .work/`, and optional `--rerun-cmd` baseline fact check.

Exit codes:
  0 = PASS or AWAITING_CONFIRM (clean `red` wave Run 1 awaiting human/integrator log review)
  2 = BOUNCE / CONFLICT / BLOCKED (mechanical rejection or gate failure; worktree kept clean)
  1 = ERROR (invalid args, bad manifest/SHA, missing repo/git)
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from locked_tests import _parse_nul_pairs, collect_locked_files  # noqa: E402
from verify_scope import (  # noqa: E402
    HEX_SHA_RE,
    analyze as analyze_scope,
    parse_plan_red_locks,
    run_git,
    split_lf_lines,
)

ROOT_GOVERNANCE_FILES: frozenset[str] = frozenset(
    {"agents.md", "protocol.md", "tracks.md", "backlog.md", "spec.md", "plan.md"}
)
TOKEN_RE = re.compile(r"^([0-9a-f]{40}):([0-9a-f]{16})$")


class KratosCtlArgParser(argparse.ArgumentParser):
    """Ensure CLI usage errors exit 1, never colliding with BOUNCE/CONFLICT exit 2."""

    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        print(
            f"[kratos_ctl] invalid arguments: {message}\n"
            "Next: run with --help for valid subcommands and flags.",
            file=sys.stderr,
        )
        raise SystemExit(1)


def resolve_repo_root(repo: Path) -> Path:
    if not repo.exists() or not repo.is_dir():
        raise RuntimeError(f"repo path does not exist: {repo}. Next: pass --repo <git-root>.")
    chk = run_git(repo, ["rev-parse", "--is-inside-work-tree"])
    if chk.returncode != 0 or chk.stdout.strip() != "true":
        raise RuntimeError(f"not a git repository: {repo.resolve()}. Next: pass --repo <git-root>.")
    top = run_git(repo, ["rev-parse", "--show-toplevel"])
    return Path(top.stdout.strip()) if (top.returncode == 0 and top.stdout.strip()) else repo.resolve()


def _norm_repo_path(rel: str) -> str:
    norm = rel.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def is_governance_path(rel: str, extra_protected: set[str] | None = None) -> bool:
    norm = _norm_repo_path(rel)
    low = norm.lower()
    if low in ROOT_GOVERNANCE_FILES or low.startswith("kratos/"):
        return True
    if extra_protected and low in {p.lower() for p in extra_protected}:
        return True
    return False


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Compile path-anchored glob where `*`/`?` never cross `/` and `**` matches across dirs."""
    out: list[str] = ["^"]
    i = 0
    n = len(pattern)
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                if i + 2 < n and pattern[i + 2] == "/":
                    out.append("(?:[^/]+/)*")
                    i += 3
                    continue
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            j = i + 1
            if j < n and pattern[j] in ("!", "^"):
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(c))
                i += 1
            else:
                body = pattern[i + 1 : j]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append(f"(?!/)([{body}])")
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def _matches_strict_allowlist(rel: str, allow_globs: list[str]) -> bool:
    """Path-anchored glob match: bare filenames stay at root, `*` never crosses `/` (use `**`)."""
    norm = _norm_repo_path(rel)
    norm_cmp = norm.lower() if os.name == "nt" else norm
    for g in allow_globs:
        ng = _norm_repo_path(g)
        ng_cmp = ng.lower() if os.name == "nt" else ng
        if _glob_to_regex(ng_cmp).match(norm_cmp):
            return True
    return False


def get_dirty_paths(repo: Path, *, ignore_work_dir: bool = False) -> list[str]:
    proc = run_git(repo, ["status", "--porcelain"])
    if proc.returncode != 0:
        raise RuntimeError(f"git status failed: {proc.stderr.strip()}")
    dirty: list[str] = []
    for ln in split_lf_lines(proc.stdout):
        if not ln.strip():
            continue
        code = ln[:2]
        path_part = ln[3:].strip().strip('"').replace("\\", "/")
        # Only ignore untracked `.work/` files (NEVER ignore staged/renamed/modified tracked entries).
        if ignore_work_dir and code == "??" and (path_part == ".work" or path_part.startswith(".work/")):
            continue
        dirty.append(ln.strip())
    return dirty


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=10,
                check=False,
            )
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def run_shell_command(
    cwd: Path,
    command: str,
    timeout_sec: int,
) -> tuple[int, str, bool]:
    """Run shell command with cross-OS process-tree kill on timeout; returns (rc, output, timed_out)."""
    kwargs: dict = {
        "cwd": str(cwd),
        "shell": True,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True

    proc = subprocess.Popen(command, **kwargs)
    try:
        out_bytes, _ = proc.communicate(timeout=timeout_sec)
        return proc.returncode, out_bytes.decode("utf-8", errors="replace"), False
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc)
        try:
            out_bytes, _ = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            out_bytes = b""
        text = out_bytes.decode("utf-8", errors="replace")
        return 124, f"{text}\n[kratos_ctl] command timed out after {timeout_sec}s: {command}\n", True


def _write_log(repo: Path, prefix: str, body: str) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    log_dir = repo / ".work" / "integrator"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{prefix}-{ts}-{uuid.uuid4().hex[:6]}.log"
    log_path.write_text(body, encoding="utf-8", errors="replace")
    return log_path


def _tail_lines(text: str, limit: int = 10) -> list[str]:
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    return lines[-limit:] if len(lines) > limit else lines


def _red_receipt_path(repo: Path, tree_oid: str) -> Path:
    return repo / ".work" / "integrator" / f"red-token-{tree_oid[:16]}.json"


def _remove_squash_msg(repo: Path) -> bool:
    gp = run_git(repo, ["rev-parse", "--git-path", "SQUASH_MSG"])
    if gp.returncode != 0 or not gp.stdout.strip():
        return False
    raw = gp.stdout.strip()
    p = Path(raw)
    if not p.is_absolute():
        p = repo / p
    existed = p.exists()
    try:
        p.unlink(missing_ok=True)
    except OSError:
        time.sleep(0.2)
        p.unlink(missing_ok=True)
    return existed


def rollback_wave(
    repo: Path,
    pre_wave: str,
    *,
    rerun_cmd: str = "",
    timeout_sec: int = 300,
) -> dict:
    """Idempotently reset repo to `<pre_wave>`, remove `SQUASH_MSG`, clean untracked except `.work/`."""
    rev = run_git(repo, ["rev-parse", "--verify", f"{pre_wave}^{{commit}}"])
    if rev.returncode != 0:
        raise RuntimeError(
            f"invalid --pre-wave commit '{pre_wave}'. "
            "Next: pass a valid commit SHA from `git rev-parse HEAD`."
        )
    pre_sha = rev.stdout.strip()

    # Check SQUASH_MSG before reset (modern git reset --hard may remove it automatically) and
    # still unlink after reset so older git/abort states never leave it behind.
    removed_squash = _remove_squash_msg(repo)

    # Retry briefly on Windows in case a terminated child process is releasing file handles.
    reset_proc = None
    for attempt in range(3):
        reset_proc = run_git(repo, ["reset", "--hard", pre_sha])
        if reset_proc.returncode == 0:
            break
        if attempt < 2:
            time.sleep(0.3)
    assert reset_proc is not None
    if reset_proc.returncode != 0:
        raise RuntimeError(
            f"git reset --hard {pre_sha[:12]} failed: {reset_proc.stderr.strip()}. "
            "Next: check for lingering processes locking worktree files and retry."
        )

    removed_squash = _remove_squash_msg(repo) or removed_squash
    clean_proc = run_git(repo, ["clean", "-fd", "-e", ".work/"])
    if clean_proc.returncode != 0:
        raise RuntimeError(f"git clean -fd -e .work/ failed: {clean_proc.stderr.strip()}")

    dirty = get_dirty_paths(repo, ignore_work_dir=True)
    if dirty:
        raise RuntimeError(
            f"worktree still dirty after rollback ({len(dirty)} item(s), e.g. {dirty[0]}). "
            "Next: inspect locked/permission-denied files manually."
        )

    result: dict = {
        "action": "rollback-wave",
        "status": "ROLLED_BACK",
        "pre_wave": pre_sha[:12],
        "squash_msg_removed": removed_squash,
        "worktree_clean": True,
    }

    if rerun_cmd:
        rc, out, timed_out = run_shell_command(repo, rerun_cmd, timeout_sec)
        log_path = _write_log(repo, "pre-wave-rerun", f"$ {rerun_cmd}\n\n{out}")
        result["pre_wave_check"] = {
            "command": rerun_cmd,
            "exit_code": rc,
            "timed_out": timed_out,
            "result": "PASS" if rc == 0 else "FAIL",
            "log_path": str(log_path),
            "tail": _tail_lines(out, 10),
        }
    return result


def load_manifest(manifest_path: Path) -> list[dict]:
    if not manifest_path.is_file():
        raise RuntimeError(
            f"manifest file not found: {manifest_path}. Next: pass --manifest <path/to/manifest.json>."
        )
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"invalid manifest JSON '{manifest_path}': {exc}") from exc

    shards = data.get("shards") if isinstance(data, dict) else None
    if not isinstance(shards, list) or not shards:
        raise RuntimeError(
            "manifest must contain non-empty `shards` list: "
            '{"shards": [{"worker": "...", "commit": "<hex-sha>", "allow": ["path/or/glob"]}]}'
        )
    parsed: list[dict] = []
    seen_workers: set[str] = set()
    for idx, entry in enumerate(shards):
        if not isinstance(entry, dict):
            raise RuntimeError(f"manifest shard #{idx} must be an object.")
        worker = str(entry.get("worker", "")).strip()
        commit = str(entry.get("commit", "")).strip()
        allow = entry.get("allow")
        if not worker:
            raise RuntimeError(f"manifest shard #{idx} missing non-empty `worker`.")
        if worker in seen_workers:
            raise RuntimeError(f"duplicate worker `{worker}` in manifest.")
        seen_workers.add(worker)
        if not HEX_SHA_RE.match(commit):
            raise RuntimeError(
                f"manifest shard `{worker}` commit `{commit}` must be an immutable 7–40 hex SHA "
                "(mutable branch names are forbidden to prevent TOCTOU)."
            )
        if not isinstance(allow, list) or not allow or not all(isinstance(a, str) and a.strip() for a in allow):
            raise RuntimeError(
                f"manifest shard `{worker}` must provide a non-empty string list `allow`."
            )
        parsed.append({"worker": worker, "commit": commit, "allow": [a.strip() for a in allow]})
    return parsed


def _load_plan_lock_refs(repo: Path, plan_paths: list[str]) -> tuple[list[str], set[str]]:
    refs: list[str] = []
    protected: set[str] = set()
    repo_res = repo.resolve()
    for raw_p in plan_paths:
        p = Path(raw_p)
        abs_p = p.resolve() if p.is_absolute() else (repo_res / p).resolve()
        if not abs_p.is_file():
            raise RuntimeError(
                f"plan file not found for --locks-from-plan '{raw_p}'. Next: pass a valid plan.md path."
            )
        if abs_p.is_relative_to(repo_res):
            protected.add(abs_p.relative_to(repo_res).as_posix())
        shas, malformed = parse_plan_red_locks(abs_p.read_text(encoding="utf-8", errors="replace"))
        if malformed:
            raise RuntimeError(
                f"plan file '{raw_p}' contains malformed red-lock anchor(s): {malformed}. "
                "Next: fix [red_lock: <7..40-hex-sha>] in plan.md before merging."
            )
        for s in shas:
            if s not in refs:
                refs.append(s)
    return refs, protected


def _preflight_shards(
    repo: Path,
    pre_sha: str,
    shards: list[dict],
    locked_files: set[str],
    extra_protected: set[str],
) -> tuple[list[dict], list[dict]]:
    """Verify every shard's three-dot diff before mutating repo; returns (resolved_shards, violations)."""
    resolved: list[dict] = []
    violations: list[dict] = []
    owner_by_path: dict[str, str] = {}

    for shard in shards:
        worker = shard["worker"]
        commit = shard["commit"]
        allow = shard["allow"]

        rev = run_git(repo, ["rev-parse", "--verify", f"{commit}^{{commit}}"])
        if rev.returncode != 0:
            raise RuntimeError(
                f"shard `{worker}` commit `{commit}` not found in repository. "
                "Next: fetch/verify commit SHA before running merge-wave."
            )
        full_sha = rev.stdout.strip()

        diff_proc = run_git(
            repo,
            ["diff", "--no-renames", "--raw", "-z", f"{pre_sha}...{full_sha}"],
        )
        if diff_proc.returncode != 0:
            raise RuntimeError(
                f"git diff {pre_sha[:12]}...{full_sha[:12]} failed for `{worker}`: {diff_proc.stderr.strip()}"
            )
        touched_entries: list[tuple[str, str, str]] = []
        for meta, raw_path in _parse_nul_pairs(diff_proc.stdout):
            rel = _norm_repo_path(raw_path)
            if not rel:
                continue
            parts = meta.split()
            new_mode = parts[1] if len(parts) >= 2 else ""
            status = parts[-1][:1] if parts else "M"
            touched_entries.append((rel, new_mode, status))

        if not touched_entries:
            violations.append(
                {"worker": worker, "code": "EMPTY_SHARD", "detail": f"`{worker}` ({full_sha[:7]}) changed 0 files"}
            )
            continue

        locked_cmp = {p.lower() for p in locked_files} if os.name == "nt" else locked_files
        touched: list[str] = []
        for rel, new_mode, status in touched_entries:
            touched.append(rel)
            rel_key = rel.lower() if os.name == "nt" else rel
            if status != "D" and new_mode == "120000":
                violations.append(
                    {
                        "worker": worker,
                        "code": "SYMLINK_FORBIDDEN",
                        "file": rel,
                        "detail": f"`{worker}` added/modified git symlink `{rel}` (mode 120000 forbidden in wave shards)",
                    }
                )
            elif is_governance_path(rel, extra_protected):
                violations.append(
                    {
                        "worker": worker,
                        "code": "GOVERNANCE_FILE_TOUCHED",
                        "file": rel,
                        "detail": f"`{worker}` touched governance file `{rel}`",
                    }
                )
            elif rel_key in locked_cmp:
                violations.append(
                    {
                        "worker": worker,
                        "code": "LOCKED_TEST_TOUCHED",
                        "file": rel,
                        "detail": f"`{worker}` touched locked test `{rel}`",
                    }
                )
            elif not _matches_strict_allowlist(rel, allow):
                violations.append(
                    {
                        "worker": worker,
                        "code": "OUT_OF_ALLOWLIST",
                        "file": rel,
                        "detail": f"`{worker}` touched `{rel}` outside allowlist {allow}",
                    }
                )
            elif rel_key in owner_by_path:
                violations.append(
                    {
                        "worker": worker,
                        "code": "SHARD_PATH_OVERLAP",
                        "file": rel,
                        "detail": f"`{rel}` modified by both `{owner_by_path[rel_key]}` and `{worker}` (move shared registration to SKELETON_WAVE)",
                    }
                )
            else:
                owner_by_path[rel_key] = worker

        resolved.append({"worker": worker, "commit": full_sha, "allow": allow, "files": touched})

    return resolved, violations


def _apply_shards_squash(work_repo: Path, resolved_shards: list[dict]) -> tuple[bool, dict | None]:
    """Sequentially squash-merge shards in `work_repo` (no rename-following); returns (ok, conflict_info)."""
    for shard in resolved_shards:
        worker = shard["worker"]
        sha = shard["commit"]
        m_proc = run_git(work_repo, ["merge", "--squash", "-X", "no-renames", sha])
        if m_proc.returncode != 0:
            unmerged = run_git(work_repo, ["diff", "--name-only", "--diff-filter=U"])
            cfiles = [ln.strip() for ln in split_lf_lines(unmerged.stdout) if ln.strip()]
            return False, {
                "worker": worker,
                "commit": sha[:12],
                "conflict_files": cfiles,
                "stderr": (m_proc.stderr or m_proc.stdout).strip()[:300],
            }
        # Skip empty squash (already applied); otherwise commit wip cleanly
        st = run_git(work_repo, ["diff", "--cached", "--quiet"])
        if st.returncode != 0:
            c_proc = run_git(work_repo, ["commit", "--no-verify", "-m", f"wip: {worker}"])
            if c_proc.returncode != 0:
                return False, {
                    "worker": worker,
                    "commit": sha[:12],
                    "conflict_files": [],
                    "stderr": c_proc.stderr.strip()[:300],
                }
    return True, None


def _post_merge_path_audit(
    work_repo: Path,
    pre_sha: str,
    resolved_shards: list[dict],
    locked_files: set[str],
    extra_protected: set[str],
) -> tuple[list[dict], set[str]]:
    """Re-verify actual `pre_sha..HEAD` changed paths & modes after squash merges (defeats rename/symlink)."""
    diff_proc = run_git(work_repo, ["diff", "--no-renames", "--raw", "-z", f"{pre_sha}..HEAD"])
    if diff_proc.returncode != 0:
        return [{"worker": "(post-merge)", "code": "POST_MERGE_DIFF_ERROR", "detail": diff_proc.stderr.strip()}], set()
    all_allows = [pat for s in resolved_shards for pat in s["allow"]]
    locked_cmp = {p.lower() for p in locked_files} if os.name == "nt" else locked_files
    violations: list[dict] = []
    changed_paths: set[str] = set()
    for meta, raw in _parse_nul_pairs(diff_proc.stdout):
        rel = _norm_repo_path(raw)
        if not rel:
            continue
        parts = meta.split()
        new_mode = parts[1] if len(parts) >= 2 else ""
        status = parts[-1][:1] if parts else "M"
        rel_key = rel.lower() if os.name == "nt" else rel
        changed_paths.add(rel_key)
        if status != "D" and new_mode == "120000":
            violations.append(
                {
                    "worker": "(post-merge)",
                    "code": "SYMLINK_FORBIDDEN",
                    "file": rel,
                    "detail": f"post-merge diff added/modified git symlink `{rel}` (mode 120000 forbidden)",
                }
            )
        elif is_governance_path(rel, extra_protected):
            violations.append(
                {
                    "worker": "(post-merge)",
                    "code": "GOVERNANCE_FILE_TOUCHED",
                    "file": rel,
                    "detail": f"post-merge diff touched governance file `{rel}`",
                }
            )
        elif rel_key in locked_cmp:
            violations.append(
                {
                    "worker": "(post-merge)",
                    "code": "LOCKED_TEST_TOUCHED",
                    "file": rel,
                    "detail": f"post-merge diff touched locked test `{rel}`",
                }
            )
        elif not _matches_strict_allowlist(rel, all_allows):
            violations.append(
                {
                    "worker": "(post-merge)",
                    "code": "OUT_OF_ALLOWLIST",
                    "file": rel,
                    "detail": f"post-merge diff touched `{rel}` outside combined allowlist",
                }
            )
    return violations, changed_paths


def _run_cmd_sequence(
    cwd: Path,
    commands: list[str],
    timeout_sec: int,
    *,
    expect_nonzero: bool = False,
) -> tuple[bool, list[dict], str]:
    checks: list[dict] = []
    log_chunks: list[str] = []
    all_ok = True
    for cmd in commands:
        rc, out, timed_out = run_shell_command(cwd, cmd, timeout_sec)
        passed = (rc != 0 and not timed_out) if expect_nonzero else (rc == 0 and not timed_out)
        log_chunks.append(f"$ {cmd}\n[exit={rc} timed_out={timed_out}]\n{out}\n")
        checks.append(
            {
                "command": cmd,
                "exit_code": rc,
                "timed_out": timed_out,
                "expected": "non-zero" if expect_nonzero else "0",
                "passed": passed,
                "tail": _tail_lines(out, 10),
            }
        )
        if not passed:
            all_ok = False
            break
    return all_ok, checks, "\n".join(log_chunks)


def merge_wave(
    repo: Path,
    *,
    wave: str,
    manifest_path: Path,
    lint_cmds: list[str],
    test_cmds: list[str],
    locked_from: list[str],
    locks_from_plan: list[str],
    message: str,
    confirm_token: str,
    timeout_sec: int,
) -> tuple[int, dict]:
    if wave not in {"skeleton", "red", "green"}:
        raise RuntimeError(f"invalid --wave '{wave}'. Next: use skeleton, red, or green.")
    if wave == "red" and not confirm_token and not test_cmds:
        raise RuntimeError(
            "red wave Run 1 requires at least one --test-cmd to verify failing assertions. "
            "Next: pass --test-cmd <cmd> (and optional --lint-cmd <cmd>)."
        )

    dirty = get_dirty_paths(repo, ignore_work_dir=True)
    if dirty:
        return 2, {
            "action": "merge-wave",
            "wave": wave,
            "status": "BLOCKED",
            "reason": f"worktree is dirty ({len(dirty)} uncommitted item(s), e.g. {dirty[0]})",
        }

    head_proc = run_git(repo, ["rev-parse", "--verify", "HEAD^{commit}"])
    if head_proc.returncode != 0:
        raise RuntimeError("HEAD is unborn. Next: create an initial commit first.")
    pre_sha = head_proc.stdout.strip()

    shards = load_manifest(manifest_path)
    plan_lock_refs, extra_protected = _load_plan_lock_refs(repo, locks_from_plan)
    all_lock_refs = list(dict.fromkeys([*locked_from, *plan_lock_refs]))
    locked_files = collect_locked_files(repo, all_lock_refs, run_git) if all_lock_refs else set()

    resolved_shards, violations = _preflight_shards(
        repo, pre_sha, shards, locked_files, extra_protected
    )
    if violations:
        return 2, {
            "action": "merge-wave",
            "wave": wave,
            "status": "BOUNCE",
            "pre_wave": pre_sha[:12],
            "violations": violations,
        }

    commit_msg = message.strip() or f"chore(kratos): merge {wave} wave ({len(resolved_shards)} shard(s))"

    # RED WAVE: isolated detached worktree + 2-step cryptographic tree_oid token (never soils main HEAD)
    if wave == "red":
        if confirm_token:
            tm = TOKEN_RE.match(confirm_token.strip())
            if not tm:
                raise RuntimeError(
                    f"invalid --confirm-token '{confirm_token}'. "
                    "Next: run red wave without --confirm-token first and pass the emitted CONFIRM_TOKEN."
                )
            expected_tree_oid = tm.group(1)
        else:
            expected_tree_oid = ""

        wt_root = repo / ".work" / "integrator"
        wt_root.mkdir(parents=True, exist_ok=True)
        wt_dir = wt_root / f"red-wt-{uuid.uuid4().hex[:8]}"
        add_wt = run_git(repo, ["worktree", "add", "--detach", str(wt_dir), pre_sha])
        if add_wt.returncode != 0:
            raise RuntimeError(f"failed to create isolated red worktree: {add_wt.stderr.strip()}")
        try:
            ok_merge, conflict = _apply_shards_squash(wt_dir, resolved_shards)
            if not ok_merge:
                return 2, {
                    "action": "merge-wave",
                    "wave": "red",
                    "status": "CONFLICT",
                    "pre_wave": pre_sha[:12],
                    "conflict": conflict,
                }
            tree_proc = run_git(wt_dir, ["rev-parse", "HEAD^{tree}"])
            if tree_proc.returncode != 0:
                raise RuntimeError(f"failed to read merged tree OID: {tree_proc.stderr.strip()}")
            tree_oid = tree_proc.stdout.strip()

            if expected_tree_oid:
                post_v, _ = _post_merge_path_audit(
                    wt_dir, pre_sha, resolved_shards, locked_files, extra_protected
                )
                if post_v:
                    return 2, {
                        "action": "merge-wave",
                        "wave": "red",
                        "status": "BOUNCE",
                        "pre_wave": pre_sha[:12],
                        "violations": post_v,
                    }
                receipt_p = _red_receipt_path(repo, expected_tree_oid)
                if tree_oid != expected_tree_oid or not receipt_p.is_file():
                    return 2, {
                        "action": "merge-wave",
                        "wave": "red",
                        "status": "BOUNCE",
                        "pre_wave": pre_sha[:12],
                        "reason": (
                            f"TOKEN_MISMATCH: missing Run 1 verification receipt or tree `{tree_oid[:12]}` "
                            f"!= confirmed `{expected_tree_oid[:12]}`; re-run red wave without --confirm-token"
                        ),
                    }
                try:
                    receipt = json.loads(receipt_p.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    receipt = {}
                log_file = Path(str(receipt.get("log_path", "")))
                log_valid = (
                    log_file.is_file()
                    and hashlib.sha256(log_file.read_bytes()).hexdigest()[:16] == tm.group(2)
                )
                if (
                    receipt.get("token") != confirm_token.strip()
                    or receipt.get("pre_wave") != pre_sha
                    or receipt.get("tree_oid") != tree_oid
                    or not log_valid
                ):
                    return 2, {
                        "action": "merge-wave",
                        "wave": "red",
                        "status": "BOUNCE",
                        "pre_wave": pre_sha[:12],
                        "reason": (
                            "TOKEN_MISMATCH: Run 1 receipt/log hash/pre_wave check failed; "
                            "re-run red wave without --confirm-token"
                        ),
                    }
            else:
                post_v, _ = _post_merge_path_audit(
                    wt_dir, pre_sha, resolved_shards, locked_files, extra_protected
                )
                if post_v:
                    return 2, {
                        "action": "merge-wave",
                        "wave": "red",
                        "status": "BOUNCE",
                        "pre_wave": pre_sha[:12],
                        "violations": post_v,
                    }
                lint_ok, lint_checks, lint_log = _run_cmd_sequence(
                    wt_dir, lint_cmds, timeout_sec, expect_nonzero=False
                )
                if not lint_ok:
                    log_path = _write_log(repo, "red-lint", lint_log)
                    return 2, {
                        "action": "merge-wave",
                        "wave": "red",
                        "status": "BOUNCE",
                        "pre_wave": pre_sha[:12],
                        "reason": "red wave failed static/lint gate (must be lint-clean before locking)",
                        "checks": lint_checks,
                        "log_path": str(log_path),
                    }
                test_ok, test_checks, test_log = _run_cmd_sequence(
                    wt_dir, test_cmds, timeout_sec, expect_nonzero=True
                )
                full_log = f"{lint_log}\n{test_log}".strip()
                log_path = _write_log(repo, "red-verify", full_log)
                if not test_ok:
                    return 2, {
                        "action": "merge-wave",
                        "wave": "red",
                        "status": "BOUNCE",
                        "pre_wave": pre_sha[:12],
                        "reason": "red wave test exited 0 (unexpected green) or timed out",
                        "checks": [*lint_checks, *test_checks],
                        "log_path": str(log_path),
                    }
                log_hash = hashlib.sha256(log_path.read_bytes()).hexdigest()[:16]
                token = f"{tree_oid}:{log_hash}"
                receipt_p = _red_receipt_path(repo, tree_oid)
                receipt_p.write_text(
                    json.dumps(
                        {
                            "pre_wave": pre_sha,
                            "tree_oid": tree_oid,
                            "log_hash": log_hash,
                            "log_path": str(log_path),
                            "token": token,
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                return 0, {
                    "action": "merge-wave",
                    "wave": "red",
                    "status": "AWAITING_CONFIRM",
                    "pre_wave": pre_sha[:12],
                    "confirm_token": token,
                    "locked_candidate_files": sorted({f for s in resolved_shards for f in s["files"]}),
                    "checks": [*lint_checks, *test_checks],
                    "log_path": str(log_path),
                    "next": (
                        "Inspect failure tail to verify real assertion/stub failure (not ImportError/syntax error), "
                        f'then re-run with `--confirm-token {token} --message "<commit-msg>"` to commit `<red_sha>`.'
                    ),
                }
        finally:
            run_git(repo, ["worktree", "remove", "--force", str(wt_dir)])
            if wt_dir.exists():
                shutil.rmtree(wt_dir, ignore_errors=True)
            run_git(repo, ["worktree", "prune"])

        # Token verified -> atomically create single non-merge <red_sha> commit on main HEAD
        ct_proc = run_git(repo, ["commit-tree", expected_tree_oid, "-p", pre_sha, "-m", commit_msg])
        if ct_proc.returncode != 0:
            raise RuntimeError(f"git commit-tree failed: {ct_proc.stderr.strip()}")
        red_sha = ct_proc.stdout.strip()
        rst = run_git(repo, ["reset", "--hard", red_sha])
        if rst.returncode != 0:
            rollback_wave(repo, pre_sha)
            raise RuntimeError(f"git reset --hard {red_sha[:12]} failed: {rst.stderr.strip()}")
        _red_receipt_path(repo, expected_tree_oid).unlink(missing_ok=True)
        return 0, {
            "action": "merge-wave",
            "wave": "red",
            "status": "PASS",
            "pre_wave": pre_sha[:12],
            "commit": red_sha[:7],
            "commit_full": red_sha,
            "locked_files": sorted({f for s in resolved_shards for f in s["files"]}),
        }

    # SKELETON & GREEN WAVES: single-lane merge on inherit worktree (reuses incremental build cache)
    ok_merge, conflict = _apply_shards_squash(repo, resolved_shards)
    if not ok_merge:
        rollback_wave(repo, pre_sha)
        return 2, {
            "action": "merge-wave",
            "wave": wave,
            "status": "CONFLICT",
            "pre_wave": pre_sha[:12],
            "conflict": conflict,
        }

    post_v, wave_changed = _post_merge_path_audit(
        repo, pre_sha, resolved_shards, locked_files, extra_protected
    )
    if post_v:
        rollback_wave(repo, pre_sha)
        return 2, {
            "action": "merge-wave",
            "wave": wave,
            "status": "BOUNCE",
            "pre_wave": pre_sha[:12],
            "violations": post_v,
        }

    pre_wave_locked_notices: list[dict] = []
    if wave == "green" and (all_lock_refs or locks_from_plan):
        cur_head = run_git(repo, ["rev-parse", "HEAD"]).stdout.strip()
        scope_rep = analyze_scope(
            repo=repo,
            base_sha=pre_sha,
            head_sha=cur_head,
            worktree=False,
            test_globs=[],
            ignore_globs=[],
            interactive_matchers=[],
            guard_matchers=[],
            assert_matchers=[],
            locked_from_refs=locked_from,
            max_lines=0,
            no_hints=True,
            no_fail=False,
            locks_from_plan=locks_from_plan,
        )
        if scope_rep["red_flags"]:
            blocking_flags: list[dict] = []
            for rf in scope_rep["red_flags"]:
                rf_file = _norm_repo_path(str(rf.get("file", "")))
                rf_key = rf_file.lower() if os.name == "nt" else rf_file
                rf_lock = str(rf.get("locked_from", "")).strip()
                if rf.get("type") == "LOCKED_TEST_MODIFIED" and rf_file and rf_key not in wave_changed and rf_lock:
                    # Confirm the modification genuinely pre-dated `<PRE_WAVE>` (e.g. approved `[TEST_DISPUTE]`)
                    pre_diff = run_git(
                        repo,
                        ["diff", "--raw", "--no-renames", rf_lock, pre_sha, "--", rf_file],
                    )
                    if pre_diff.returncode == 0 and pre_diff.stdout.strip():
                        pre_wave_locked_notices.append(rf)
                        continue
                blocking_flags.append(rf)
            if blocking_flags:
                rollback_wave(repo, pre_sha)
                return 2, {
                    "action": "merge-wave",
                    "wave": "green",
                    "status": "BOUNCE",
                    "pre_wave": pre_sha[:12],
                    "reason": "verify_scope flagged locked-test or protocol-gate violation before build",
                    "red_flags": blocking_flags,
                }

    all_cmds = [*lint_cmds, *test_cmds]
    cmds_ok, checks, cmd_log = _run_cmd_sequence(repo, all_cmds, timeout_sec, expect_nonzero=False)
    log_path = _write_log(repo, wave, cmd_log) if all_cmds else None
    if not cmds_ok:
        rollback_wave(repo, pre_sha)
        return 2, {
            "action": "merge-wave",
            "wave": wave,
            "status": "BOUNCE",
            "pre_wave": pre_sha[:12],
            "reason": f"{wave} wave gate command failed (rolled back cleanly to {pre_sha[:12]})",
            "checks": checks,
            "log_path": str(log_path) if log_path else None,
        }

    post_dirty = get_dirty_paths(repo, ignore_work_dir=True)
    if post_dirty:
        rollback_wave(repo, pre_sha)
        return 2, {
            "action": "merge-wave",
            "wave": wave,
            "status": "BOUNCE",
            "pre_wave": pre_sha[:12],
            "reason": f"gate commands left dirty worktree ({post_dirty[0]}); rolled back cleanly",
            "log_path": str(log_path) if log_path else None,
        }

    soft = run_git(repo, ["reset", "--soft", pre_sha])
    if soft.returncode != 0:
        rollback_wave(repo, pre_sha)
        raise RuntimeError(f"git reset --soft {pre_sha[:12]} failed: {soft.stderr.strip()}")
    fin = run_git(repo, ["commit", "-m", commit_msg])
    if fin.returncode != 0:
        rollback_wave(repo, pre_sha)
        raise RuntimeError(f"final wave commit failed: {fin.stderr.strip()}")
    final_sha = run_git(repo, ["rev-parse", "HEAD"]).stdout.strip()

    res: dict = {
        "action": "merge-wave",
        "wave": wave,
        "status": "PASS",
        "pre_wave": pre_sha[:12],
        "commit": final_sha[:7],
        "commit_full": final_sha,
        "checks": checks,
        "log_path": str(log_path) if log_path else None,
    }
    if pre_wave_locked_notices:
        res["pre_wave_locked_notices"] = pre_wave_locked_notices
    return 0, res


def render_summary(data: dict) -> str:
    ctx = " ".join(p for p in (data.get("action", ""), data.get("wave", "")) if p)
    lines = [f"STATUS: {data['status']} ({ctx})" if ctx else f"STATUS: {data['status']}"]
    if data.get("pre_wave"):
        lines.append(f"PRE_WAVE: {data['pre_wave']}")
    if data.get("commit"):
        lines.append(f"COMMIT: {data['commit']}")
    if data.get("confirm_token"):
        lines.append(f"CONFIRM_TOKEN: {data['confirm_token']}")
    if data.get("locked_files"):
        lines.append(f"LOCKED_FILES ({len(data['locked_files'])}): {', '.join(data['locked_files'][:6])}")
    if data.get("locked_candidate_files"):
        lines.append(
            f"CANDIDATE_FILES ({len(data['locked_candidate_files'])}): "
            f"{', '.join(data['locked_candidate_files'][:6])}"
        )
    if data.get("reason"):
        lines.append(f"REASON: {data['reason']}")
    for v in data.get("violations", [])[:5]:
        lines.append(f"VIOLATION [{v['code']}]: {v['detail']}")
    for rf in data.get("red_flags", [])[:5]:
        lines.append(f"RED_FLAG [{rf['type']}]: {rf['detail']}")
    if data.get("pre_wave_locked_notices"):
        notice_files = sorted({str(n.get("file", "")) for n in data["pre_wave_locked_notices"] if n.get("file")})
        lines.append(
            f"PRE_WAVE_LOCKED_NOTICES ({len(notice_files)}): {', '.join(notice_files[:6])} "
            "(pre-dated PRE_WAVE; verify [TEST_DISPUTE] / git notes in cold e2a-verifier)"
        )
    if data.get("conflict"):
        c = data["conflict"]
        lines.append(
            f"CONFLICT: worker={c['worker']} commit={c['commit']} files={c.get('conflict_files', [])}"
        )
    for chk in data.get("checks", [])[:4]:
        state = "OK" if chk["passed"] else "FAIL"
        lines.append(f"CHECK [{state} exit={chk['exit_code']}]: {chk['command']}")
        if (not chk["passed"] or chk["expected"] == "non-zero") and chk.get("tail"):
            for tl in chk["tail"][-8:]:
                lines.append(f"  | {tl[:140]}")
    if data.get("pre_wave_check"):
        pw = data["pre_wave_check"]
        lines.append(f"PRE_WAVE_CHECK: {pw['result']} (exit={pw['exit_code']}) — {pw['command']}")
        for tl in pw.get("tail", [])[-8:]:
            lines.append(f"  | {tl[:140]}")
        if pw.get("log_path"):
            lines.append(f"LOG: {pw['log_path']}")
    if data.get("log_path"):
        lines.append(f"LOG: {data['log_path']}")
    if data.get("next"):
        lines.append(f"NEXT: {data['next']}")
    return "\n".join(lines)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    ap = KratosCtlArgParser(
        description="Kratos stateless single-lane /swarm Git wave controller (zero Markdown writes)"
    )
    sub = ap.add_subparsers(dest="subcommand", required=True)

    pm = sub.add_parser("merge-wave", help="Pre-flight, squash-merge, verify, and atomically commit or roll back a wave")
    pm.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    pm.add_argument("--wave", required=True, choices=("skeleton", "red", "green"), help="Wave type")
    pm.add_argument("--manifest", required=True, help="JSON manifest path with immutable shard commit SHAs and allowlists")
    pm.add_argument("--lint-cmd", action="append", default=[], help="Static/lint command (must exit 0; repeatable)")
    pm.add_argument("--test-cmd", action="append", default=[], help="Test/gate command (green=exit 0, red=exit != 0; repeatable)")
    pm.add_argument("--locked-from", action="append", default=[], help="Existing red-lock commit SHA (repeatable)")
    pm.add_argument("--locks-from-plan", action="append", default=[], help="Read-only plan.md path for [red_lock] discovery")
    pm.add_argument("--message", default="", help="Final squashed commit message")
    pm.add_argument("--confirm-token", default="", help="Red-wave Run 2 token emitted by Run 1")
    pm.add_argument("--timeout", type=int, default=300, help="Per-command timeout in seconds (default: 300)")
    pm.add_argument("--json", action="store_true", help="Emit machine-readable JSON")

    pr = sub.add_parser("rollback-wave", help="Idempotently reset to <PRE_WAVE>, delete SQUASH_MSG, clean except .work/")
    pr.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    pr.add_argument("--pre-wave", required=True, help="Commit SHA to restore")
    pr.add_argument("--rerun-cmd", default="", help="Optional command to run once on clean <PRE_WAVE> for baseline fact check")
    pr.add_argument("--timeout", type=int, default=300, help="Timeout in seconds (default: 300)")
    pr.add_argument("--json", action="store_true", help="Emit machine-readable JSON")

    args = ap.parse_args()
    try:
        repo_root = resolve_repo_root(Path(args.repo))
        if args.subcommand == "rollback-wave":
            data = rollback_wave(
                repo_root,
                args.pre_wave,
                rerun_cmd=args.rerun_cmd,
                timeout_sec=args.timeout,
            )
            rc = 0
        else:
            rc, data = merge_wave(
                repo_root,
                wave=args.wave,
                manifest_path=Path(args.manifest),
                lint_cmds=args.lint_cmd,
                test_cmds=args.test_cmd,
                locked_from=args.locked_from,
                locks_from_plan=args.locks_from_plan,
                message=args.message,
                confirm_token=args.confirm_token,
                timeout_sec=args.timeout,
            )
    except Exception as exc:  # noqa: BLE001
        print(f"[kratos_ctl] error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(render_summary(data))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
