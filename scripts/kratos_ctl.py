#!/usr/bin/env python3
"""Kratos Wave Controller (`kratos_ctl.py`): stateless single-lane Git merge & rollback CLI.

Pure Python stdlib + `git` CLI (zero external deps, zero language wordlists, zero Markdown writes).
Handles mechanical `/swarm` integrator Git wave operations safely across Windows/POSIX:
  - `merge-wave`     Pre-flight allowlist/governance/lock/overlap checks, sequential `--squash`,
                     isolated detached-worktree 2-step token-bound `red` verification, `verify_scope`
                     audit for `green`, optional `--collect-all-lint` full lint collection, command
                     execution with tree-kill timeout, atomic commit or clean rollback.
  - `preflight`      Non-committing streaming preflight of 1..K arrived shards on detached HEAD
                     (reuses warm incremental cache, collects all lint failures by default, never
                     moves branch ref or emits tokens, always rolls back cleanly).
  - `rollback-wave`  Idempotent cross-OS reset to `<PRE_WAVE>`, `SQUASH_MSG` removal,
                     `git clean -fd -e .work/`, and optional `--rerun-cmd` baseline fact check.

Exit codes:
  0 = PASS, PREFLIGHT_PASS, or AWAITING_CONFIRM (clean `red` wave Run 1 awaiting log review)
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

from locked_tests import _parse_nul_pairs, collect_locked_files, get_hidden_index_flags  # noqa: E402
from verify_scope import (  # noqa: E402
    HEX_SHA_RE,
    analyze as analyze_scope,
    parse_plan_red_locks,
    run_git,
    split_lf_lines,
)

ROOT_GOVERNANCE_FILES: frozenset[str] = frozenset(
    {
        "agents.md",
        "agents.local.md",
        "gemini.md",
        "protocol.md",
        "tracks.md",
        "backlog.md",
        "spec.md",
        "plan.md",
        ".gitattributes",
        ".gitmodules",
    }
)
ANY_DEPTH_GOVERNANCE_NAMES: frozenset[str] = frozenset(
    {"agents.md", "agents.local.md", "gemini.md", ".gitattributes"}
)
GOVERNANCE_PREFIXES: tuple[str, ...] = (
    "kratos/",
    ".agents/",
    ".agent/",
    "_agents/",
    "_agent/",
    ".githooks/",
    ".work/",
)
_WIN_CMD_NOT_FOUND_RE = re.compile(
    r"(?:is not recognized as an internal or external command|不是内部或外部命令)",
    re.IGNORECASE,
)


def _decode_process_output(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        if os.name == "nt":
            for enc in ("oem", "mbcs"):
                try:
                    return raw.decode(enc)
                except (LookupError, UnicodeDecodeError):
                    pass
        return raw.decode("utf-8", errors="replace")
TOKEN_RE = re.compile(r"^([0-9a-f]{40}):([0-9a-f]{16})$")
RED_PENDING_REF_PREFIX = "refs/kratos/red-pending/"
WINDOWS_BATCH_SUFFIXES: frozenset[str] = frozenset({".cmd", ".bat", ".btm"})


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
    norm = re.sub(r"/+", "/", rel.replace("\\", "/"))
    while norm.startswith("./") or norm.startswith("/"):
        norm = norm[2:] if norm.startswith("./") else norm[1:]
    return norm


def is_governance_path(rel: str, extra_protected: set[str] | None = None) -> bool:
    norm = _norm_repo_path(rel)
    low = norm.lower()
    basename = low.rsplit("/", 1)[-1]
    if (
        low in ROOT_GOVERNANCE_FILES
        or basename in ANY_DEPTH_GOVERNANCE_NAMES
        or low.startswith(GOVERNANCE_PREFIXES)
    ):
        return True
    if extra_protected and low in {_norm_repo_path(p).lower() for p in extra_protected}:
        return True
    return False


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Compile path-anchored glob where `*`/`?` and intra-segment `**` never cross `/`; only whole-segment `**` crosses dirs."""
    out: list[str] = ["^"]
    i = 0
    n = len(pattern)
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                at_seg_start = i == 0 or pattern[i - 1] == "/"
                if at_seg_start and i + 2 < n and pattern[i + 2] == "/":
                    out.append("(?:[^/]+/)*")
                    i += 3
                    continue
                if at_seg_start and i + 2 == n:
                    out.append(".*")
                    i += 2
                    continue
                # Intra-segment `**` (e.g. `src/auth**` or `src/**.py`) must NOT cross `/`.
                out.append("[^/]*")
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


def get_dirty_paths(
    repo: Path,
    *,
    ignore_work_dir: bool = False,
    tracked_only: bool = False,
) -> list[str]:
    proc = run_git(repo, ["status", "--porcelain", "-unormal"])
    if proc.returncode != 0:
        raise RuntimeError(f"git status failed: {proc.stderr.strip()}")
    dirty: list[str] = []
    for ln in split_lf_lines(proc.stdout):
        if not ln.strip():
            continue
        code = ln[:2]
        if tracked_only and code == "??":
            continue
        path_part = ln[3:].strip().strip('"').replace("\\", "/")
        # Only ignore untracked `.work/` files (NEVER ignore staged/renamed/modified tracked entries).
        if ignore_work_dir and code == "??" and (path_part == ".work" or path_part.startswith(".work/")):
            continue
        dirty.append(ln.strip())
    for flag_label, rel in get_hidden_index_flags(repo, run_git):
        tag = "S" if flag_label == "skip-worktree" else "h"
        dirty.append(f"{tag}  {rel} ({flag_label})")
    return dirty


def _snapshot_head_refs(repo: Path) -> dict[str, str]:
    proc = run_git(repo, ["for-each-ref", "--format=%(refname)%09%(objectname)", "refs/heads"])
    if proc.returncode != 0:
        return {}
    out: dict[str, str] = {}
    for ln in split_lf_lines(proc.stdout):
        if "\t" not in ln:
            continue
        refname, oid = ln.split("\t", 1)
        if refname:
            out[refname] = oid.strip()
    return out


def _check_branch_drift(repo: Path, orig_branch_ref: str, pre_sha: str) -> str | None:
    """Return current SHA if `orig_branch_ref` still exists and moved away from `pre_sha`."""
    if not orig_branch_ref:
        return None
    chk = run_git(repo, ["rev-parse", "--verify", f"{orig_branch_ref}^{{commit}}"])
    if chk.returncode == 0:
        cur_sha = chk.stdout.strip()
        if cur_sha and cur_sha != pre_sha:
            return cur_sha
    return None


def _branch_drift_payload(
    *,
    action: str,
    wave: str,
    pre_sha: str,
    orig_branch: str,
    orig_branch_ref: str,
    drifted_sha: str,
    checks: list[dict],
    log_path: Path | None,
    shards: list[str] | None = None,
) -> tuple[int, dict]:
    label = orig_branch or orig_branch_ref
    payload: dict = {
        "action": action,
        "wave": wave,
        "status": "BLOCKED",
        "pre_wave": pre_sha[:12],
        "branch_drifted_to": drifted_sha[:12],
        "branch_drifted_full": drifted_sha,
        "reason": (
            f"BRANCH_DRIFT: active branch `{label}` moved from `{pre_sha[:12]}` to `{drifted_sha[:12]}` "
            "during wave (rogue gate mutation or concurrent commit); branch ref preserved to avoid data loss — "
            f"inspect `git diff {pre_sha[:12]}..{drifted_sha[:12]}` and reset manually if unintended"
        ),
        "checks": checks,
        "log_path": str(log_path) if log_path else None,
    }
    if shards is not None:
        payload["shards"] = shards
    return 2, payload


def _check_post_cmd_integrity(
    repo: Path,
    *,
    pre_sha: str,
    pre_cmd_head: str,
    pre_cmd_tree: str,
    orig_branch_ref: str,
    pre_heads: dict[str, str],
) -> tuple[str | None, list[str]]:
    """Verify detached HEAD, tree OID, orig_branch_ref, and refs/heads/* were untouched by gate commands."""
    drifted_sha = _check_branch_drift(repo, orig_branch_ref, pre_sha)
    if drifted_sha:
        return drifted_sha, [f"active branch `{orig_branch_ref}` drifted to `{drifted_sha[:12]}`"]
    issues: list[str] = []
    post_cmd_ref = _current_branch_ref(repo)
    if post_cmd_ref:
        issues.append(f"HEAD attached to `{post_cmd_ref}`")
    post_head_proc = run_git(repo, ["rev-parse", "HEAD"])
    post_cmd_head = post_head_proc.stdout.strip() if post_head_proc.returncode == 0 else ""
    if post_cmd_head != pre_cmd_head:
        issues.append(f"HEAD moved from `{pre_cmd_head[:12]}` to `{post_cmd_head[:12] or '(missing)'}`")
    post_tree_proc = run_git(repo, ["rev-parse", "HEAD^{tree}"])
    post_cmd_tree = post_tree_proc.stdout.strip() if post_tree_proc.returncode == 0 else ""
    if post_cmd_tree != pre_cmd_tree:
        issues.append("HEAD tree mutated")
    if orig_branch_ref:
        orig_chk = run_git(repo, ["rev-parse", "--verify", f"{orig_branch_ref}^{{commit}}"])
        if orig_chk.returncode != 0:
            issues.append(f"active branch `{orig_branch_ref}` deleted")
    post_heads = _snapshot_head_refs(repo)
    if post_heads != pre_heads:
        mutated: list[str] = []
        for ref in sorted(set(pre_heads) | set(post_heads)):
            if pre_heads.get(ref) != post_heads.get(ref):
                mutated.append(ref)
        if mutated:
            issues.append(f"branch ref(s) mutated: {', '.join(mutated[:4])}")
    return None, issues


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    try:
        if os.name == "nt":
            if proc.poll() is None:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
        except OSError:
            pass


def _win32_create_kill_on_close_job() -> int | None:
    """Create an anonymous Win32 Job Object with KILL_ON_JOB_CLOSE (kernel reaps whole tree, zero PID reuse)."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rt", "wt", "ot")]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            kernel32.CloseHandle(job)
            return None
        return int(job)
    except Exception:  # noqa: BLE001
        return None


def _win32_assign_and_close_job(job: int | None, proc: subprocess.Popen[bytes] | None, *, close: bool) -> None:
    if os.name != "nt" or not job:
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        if proc is not None and hasattr(proc, "_handle") and proc._handle:
            kernel32.AssignProcessToJobObject(job, int(proc._handle))
        if close:
            kernel32.CloseHandle(job)
    except Exception:  # noqa: BLE001
        pass


def _build_command_env(env_overrides: dict[str, str | None] | None) -> dict[str, str] | None:
    if not env_overrides:
        return None
    env = dict(os.environ)
    for k, v in env_overrides.items():
        if v is None:
            if os.name == "nt":
                for ek in [ek for ek in env if ek.lower() == k.lower()]:
                    env.pop(ek, None)
            else:
                env.pop(k, None)
        else:
            env[k] = v
    return env


def _format_cmd_spec(spec: str | list[str]) -> str:
    if isinstance(spec, str):
        return spec
    return " ".join(spec)


def _resolve_win_exe_in_cwd(exe: str, cwd: Path, env: dict[str, str] | None) -> str:
    """Resolve executable relative to `cwd` and merged `env['PATH']` (handles PATHEXT on Windows)."""
    cleaned = exe.rstrip(" .")
    if not cleaned:
        raise RuntimeError(f"invalid empty executable path `{exe}` in manifest argv.")
    if "::" in cleaned or (len(cleaned) > 2 and ":" in cleaned[2:]):
        raise RuntimeError(f"NTFS alternate data stream path `{exe}` forbidden in manifest argv.")
    path_str = None
    if env is not None:
        for k, v in env.items():
            if k.lower() == "path":
                path_str = v
                break
    # If exe contains path separators, resolve relative to `cwd` (never kratos_ctl's own CWD)
    if "/" in cleaned or "\\" in cleaned:
        cand = Path(cleaned)
        if not cand.is_absolute():
            cand = cwd / cand
        if cand.is_file():
            return str(cand)
        pathext = (os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";")
        for ext in pathext:
            if not ext:
                continue
            cand_ext = Path(str(cand) + ext)
            if cand_ext.is_file():
                return str(cand_ext)
        return str(cand)
    found = shutil.which(cleaned, path=path_str)
    return found or cleaned


def _prepare_argv_for_exec(
    argv: list[str],
    cwd: Path,
    env_overrides: dict[str, str | None] | None = None,
) -> list[str]:
    if not argv or not isinstance(argv[0], str) or not argv[0].strip():
        raise RuntimeError("empty argv command in manifest.")
    if any("\x00" in a for a in argv):
        raise RuntimeError("NUL byte forbidden in manifest argv.")
    if os.name != "nt":
        return list(argv)
    raw_exe = argv[0]
    if raw_exe != raw_exe.rstrip(" ."):
        raise RuntimeError(
            f"manifest argv[0] `{raw_exe}` has trailing space/dot (Win32 path normalization risk). "
            "Next: remove trailing space/dot from executable path."
        )
    eff_env = _build_command_env(env_overrides)
    resolved = _resolve_win_exe_in_cwd(raw_exe, cwd, eff_env)
    suffix = Path(resolved).suffix.lower()
    stem = Path(resolved).stem.lower()
    if suffix in WINDOWS_BATCH_SUFFIXES or stem == "cmd":
        raise RuntimeError(
            f"manifest argv cannot safely invoke Windows batch wrapper / cmd.exe (`{resolved}`) "
            "under shell=False (BatBadBut / cmd.exe quoting risk). "
            "Next: pass `.cmd`/`.bat` tools (e.g. npm/npx/oxlint) as a plain string in manifest "
            "`lint_cmds`/`test_cmds`, or invoke the underlying native `.exe` directly."
        )
    return [resolved, *argv[1:]]


def _preflight_command_specs(
    cwd: Path,
    commands: list[str | list[str]],
    env_overrides: dict[str, str | None] | None = None,
) -> None:
    """Validate all argv executables & env overrides BEFORE mutating worktree (no post-squash crash)."""
    if env_overrides:
        for k, v in env_overrides.items():
            if "=" in k or "\x00" in k:
                raise RuntimeError(f"invalid manifest env key `{k!r}` (cannot contain `=` or NUL).")
            if v is not None and "\x00" in v:
                raise RuntimeError(f"invalid manifest env value for `{k}` (cannot contain NUL).")
    for cmd in commands:
        if isinstance(cmd, list):
            _prepare_argv_for_exec(cmd, cwd, env_overrides)


def run_shell_command(
    cwd: Path,
    command: str | list[str],
    timeout_sec: int,
    *,
    env_overrides: dict[str, str | None] | None = None,
) -> tuple[int, str, bool, bool]:
    """Run string (shell=True) or argv list (shell=False) with kernel Job Object / pgid tree reaping.

    Returns `(exit_code, combined_output, timed_out, spawn_failed)`.
    """
    use_shell = isinstance(command, str)
    exec_target: str | list[str] = (
        command if use_shell else _prepare_argv_for_exec(command, cwd, env_overrides)
    )
    kwargs: dict = {
        "cwd": str(cwd),
        "shell": use_shell,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
    }
    env = _build_command_env(env_overrides)
    if env is not None:
        kwargs["env"] = env
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True

    job = _win32_create_kill_on_close_job()
    proc: subprocess.Popen[bytes] | None = None
    try:
        try:
            proc = subprocess.Popen(exec_target, **kwargs)
        except OSError as exc:
            cmd_disp = _format_cmd_spec(command)
            return 127, f"[kratos_ctl] failed to spawn command `{cmd_disp}`: {exc}\n", False, True

        _win32_assign_and_close_job(job, proc, close=False)
        try:
            out_bytes, _ = proc.communicate(timeout=timeout_sec)
            out_text = _decode_process_output(out_bytes)
            shell_spawn_failed = False
            if use_shell:
                if os.name == "nt":
                    shell_spawn_failed = proc.returncode == 9009 or (
                        proc.returncode == 1 and bool(_WIN_CMD_NOT_FOUND_RE.search(out_text))
                    )
                else:
                    shell_spawn_failed = proc.returncode in (126, 127)
            return proc.returncode, out_text, False, shell_spawn_failed
        except subprocess.TimeoutExpired:
            _kill_process_tree(proc)
            try:
                out_bytes, _ = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                out_bytes = b""
            text = out_bytes.decode("utf-8", errors="replace")
            cmd_disp = _format_cmd_spec(command)
            return (
                124,
                f"{text}\n[kratos_ctl] command timed out after {timeout_sec}s: {cmd_disp}\n",
                True,
                False,
            )
    finally:
        # Closing Win32 Job Object kills ALL surviving child/grandchild processes atomically (zero PID reuse);
        # on POSIX, killpg reaps the session group cleanly.
        if os.name == "nt":
            _win32_assign_and_close_job(job, None, close=True)
        elif proc is not None:
            _kill_process_tree(proc)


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


def _red_inflight_path(repo: Path) -> Path:
    return repo / ".work" / "integrator" / "red-inflight.json"


def _wave_inflight_path(repo: Path) -> Path:
    return repo / ".work" / "integrator" / "wave-inflight.json"


def _preflight_inflight_path(repo: Path) -> Path:
    return repo / ".work" / "integrator" / "preflight-inflight.json"


def _inflight_marker_paths(repo: Path) -> tuple[tuple[Path, str], ...]:
    return (
        (_red_inflight_path(repo), "RED_WAVE"),
        (_wave_inflight_path(repo), "WAVE"),
        (_preflight_inflight_path(repo), "preflight"),
    )


def _red_pending_ref(tree_oid: str) -> str:
    return f"{RED_PENDING_REF_PREFIX}{tree_oid[:16]}"


def _stable_hash(payload: object) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _read_json_dict(path: Path) -> dict:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _acquire_inflight_marker(inflight_p: Path, payload: dict) -> bool:
    """Atomically create an inflight sentinel via O_CREAT|O_EXCL (returns False on concurrent clash)."""
    inflight_p.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    try:
        fd = os.open(str(inflight_p), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return False
    try:
        os.write(fd, raw)
    finally:
        os.close(fd)
    return True


def _current_branch_ref(repo: Path) -> str:
    sym = run_git(repo, ["symbolic-ref", "HEAD"])
    if sym.returncode == 0 and sym.stdout.strip():
        return sym.stdout.strip()
    return ""


def _current_branch_name(repo: Path) -> str:
    ref = _current_branch_ref(repo)
    if ref.startswith("refs/heads/"):
        return ref[len("refs/heads/") :]
    if ref:
        return ref
    return "HEAD"


def _branch_ref_from_name(branch_name: str, explicit_ref: str = "") -> str:
    ref = explicit_ref.strip()
    if ref.startswith("refs/heads/"):
        return ref
    name = branch_name.strip()
    if not name or name == "HEAD":
        return ""
    if name.startswith("refs/heads/"):
        return name
    return f"refs/heads/{name}"


def _reattach_branch_if_needed(
    repo: Path,
    orig_branch: str,
    *,
    orig_branch_ref: str = "",
    restore_sha: str = "",
) -> None:
    target_ref = _branch_ref_from_name(orig_branch, orig_branch_ref)
    if not target_ref:
        return
    # Only re-attach when currently detached (NEVER force-switch away from another active branch).
    if _current_branch_ref(repo):
        return
    ref_chk = run_git(repo, ["rev-parse", "--verify", f"{target_ref}^{{commit}}"])
    if ref_chk.returncode != 0:
        if not restore_sha:
            raise RuntimeError(
                f"branch ref `{target_ref}` no longer exists while restoring after detached wave."
            )
        mk = run_git(repo, ["update-ref", target_ref, restore_sha])
        if mk.returncode != 0:
            raise RuntimeError(
                f"git update-ref {target_ref} {restore_sha[:12]} failed while restoring deleted branch: "
                f"{mk.stderr.strip()}"
            )
    # Use `git symbolic-ref HEAD <refs/heads/...>` + `git reset --hard` instead of `git checkout`
    # so same-name tags (e.g. refs/tags/v1 + refs/heads/v1) or `heads/*` branches NEVER stay detached.
    sym = run_git(repo, ["symbolic-ref", "HEAD", target_ref])
    if sym.returncode != 0:
        raise RuntimeError(
            f"git symbolic-ref HEAD {target_ref} failed while restoring branch: {sym.stderr.strip()}"
        )
    cur_sha = run_git(repo, ["rev-parse", "--verify", "HEAD^{commit}"])
    if cur_sha.returncode != 0 or _current_branch_ref(repo) != target_ref:
        raise RuntimeError(f"failed to verify re-attached branch ref `{target_ref}`.")
    for attempt in range(3):
        rst = run_git(repo, ["reset", "--hard", cur_sha.stdout.strip()])
        if rst.returncode == 0:
            return
        if attempt < 2:
            time.sleep(0.3)
    raise RuntimeError(
        f"git reset --hard failed while syncing worktree to `{target_ref}`: {rst.stderr.strip()}"
    )


def _prune_pending_red_refs_for_pre_wave(
    repo: Path,
    pre_sha: str,
    *,
    keep_ref: str = "",
) -> None:
    """Clean orphaned `refs/kratos/red-pending/*` rooted at `pre_sha` or any older ancestor of `pre_sha`."""
    ls = run_git(repo, ["for-each-ref", "--format=%(refname) %(objectname)", RED_PENDING_REF_PREFIX])
    if ls.returncode != 0:
        return
    for ln in split_lf_lines(ls.stdout):
        parts = ln.strip().split()
        if len(parts) != 2:
            continue
        refname, oid = parts
        if keep_ref and refname == keep_ref:
            continue
        par = run_git(repo, ["rev-list", "--parents", "-n", "1", oid])
        if par.returncode != 0:
            continue
        parents = par.stdout.strip().split()[1:]
        is_stale_ancestor = pre_sha in parents or any(
            run_git(repo, ["merge-base", "--is-ancestor", p, pre_sha]).returncode == 0
            for p in parents
        )
        if is_stale_ancestor:
            run_git(repo, ["update-ref", "-d", refname])
            tree_prefix = refname[len(RED_PENDING_REF_PREFIX) :]
            if tree_prefix:
                (repo / ".work" / "integrator" / f"red-token-{tree_prefix}.json").unlink(missing_ok=True)


def _clear_hidden_index_flags(repo: Path) -> None:
    """Remove skip-worktree / assume-unchanged bits via `-z --stdin` (immune to Win32 32KB argv limit)."""
    hidden = get_hidden_index_flags(repo, run_git)
    if not hidden:
        return
    skip_paths = sorted({rel for flag, rel in hidden if flag == "skip-worktree"})
    assume_paths = sorted({rel for flag, rel in hidden if flag == "assume-unchanged"})
    if skip_paths:
        payload = ("\0".join(skip_paths) + "\0").encode("utf-8")
        run_git(repo, ["update-index", "--no-skip-worktree", "-z", "--stdin"], input_bytes=payload)
    if assume_paths:
        payload = ("\0".join(assume_paths) + "\0").encode("utf-8")
        run_git(repo, ["update-index", "--no-assume-unchanged", "-z", "--stdin"], input_bytes=payload)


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
    orig_branch: str = "",
    orig_branch_ref: str = "",
    rerun_cmd: str = "",
    timeout_sec: int = 300,
    prune_pending_refs: bool | None = False,
    force_detach_on_mismatch: bool = False,
    preserve_concurrent_branch: bool = False,
    trust_caller_state: bool = False,
) -> dict:
    """Idempotently reset repo to `<pre_wave>`, remove `SQUASH_MSG`, clean untracked except `.work/`."""
    # Resolve --pre-wave and validate against any inflight sentinel BEFORE mutating branch/worktree.
    rev = run_git(repo, ["rev-parse", "--verify", f"{pre_wave}^{{commit}}"])
    if rev.returncode != 0:
        raise RuntimeError(
            f"invalid --pre-wave commit '{pre_wave}'. "
            "Next: pass a valid commit SHA from `git rev-parse HEAD`."
        )
    pre_sha = rev.stdout.strip()

    has_preflight_only = (
        _preflight_inflight_path(repo).is_file()
        and not _red_inflight_path(repo).is_file()
        and not _wave_inflight_path(repo).is_file()
    )
    reattach_ref = _branch_ref_from_name(orig_branch, orig_branch_ref)
    cur_ref = _current_branch_ref(repo)
    if not trust_caller_state:
        for inflight_p, marker_label in _inflight_marker_paths(repo):
            if not inflight_p.is_file():
                continue
            inflight_data = _read_json_dict(inflight_p)
            inf_pre = str(inflight_data.get("pre_wave", "")).strip()
            if inf_pre and pre_sha != inf_pre:
                raise RuntimeError(
                    f"--pre-wave `{pre_sha[:12]}` does not match interrupted {marker_label} pre_wave `{inf_pre[:12]}` "
                    f"in `{inflight_p.relative_to(repo).as_posix()}`. "
                    f"Next: pass `--pre-wave {inf_pre}` to restore safely without advancing or rewinding branch history."
                )
            marker_ref = _branch_ref_from_name(
                str(inflight_data.get("orig_branch", "")),
                str(inflight_data.get("orig_branch_ref", "")),
            )
            if marker_ref:
                if reattach_ref and reattach_ref != marker_ref:
                    raise RuntimeError(
                        f"conflicting interrupted inflight branches `{reattach_ref}` vs `{marker_ref}`. "
                        "Next: inspect `.work/integrator/*-inflight.json` before rollback."
                    )
                reattach_ref = marker_ref
    if reattach_ref and cur_ref and cur_ref != reattach_ref:
        if force_detach_on_mismatch:
            # A rogue gate command switched HEAD to another branch during detached wave -> detach safely first.
            _clear_hidden_index_flags(repo)
            det_rec = run_git(repo, ["checkout", "--detach", "-f", pre_sha])
            if det_rec.returncode != 0:
                raise RuntimeError(
                    f"failed to detach from hijacked branch `{cur_ref}` during rollback: {det_rec.stderr.strip()}"
                )
        else:
            raise RuntimeError(
                f"active branch `{_current_branch_name(repo)}` does not match interrupted wave branch "
                f"`{reattach_ref[len('refs/heads/'):]}`. "
                f"Next: switch back or run `git checkout --detach {pre_sha[:12]}` before rollback."
            )
    elif not reattach_ref and cur_ref and force_detach_on_mismatch:
        # Wave started detached, but a rogue gate command attached HEAD to a branch -> return to detached.
        _clear_hidden_index_flags(repo)
        det_rec = run_git(repo, ["checkout", "--detach", "-f", pre_sha])
        if det_rec.returncode != 0:
            raise RuntimeError(
                f"failed to restore detached HEAD from `{cur_ref}` during rollback: {det_rec.stderr.strip()}"
            )

    # Clear hidden index bits & reset/clean BEFORE re-attaching branch so `--skip-worktree` cannot deadlock.
    _clear_hidden_index_flags(repo)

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
    clean_proc = None
    for attempt in range(3):
        # Double `-f` cleans untracked nested `.git` dirs; leading `/` anchors exclude to root `.work/` only.
        clean_proc = run_git(repo, ["clean", "-ffd", "-e", "/.work/"])
        if clean_proc.returncode == 0:
            break
        if attempt < 2:
            time.sleep(0.3)
    assert clean_proc is not None
    if clean_proc.returncode != 0:
        raise RuntimeError(f"git clean -ffd -e /.work/ failed: {clean_proc.stderr.strip()}")

    if reattach_ref and not _current_branch_ref(repo):
        _reattach_branch_if_needed(
            repo,
            reattach_ref[len("refs/heads/") :],
            orig_branch_ref=reattach_ref,
            restore_sha=pre_sha,
        )
        head_after = run_git(repo, ["rev-parse", "HEAD"])
        if head_after.returncode == 0 and head_after.stdout.strip() != pre_sha:
            if not preserve_concurrent_branch:
                rst2 = run_git(repo, ["reset", "--hard", pre_sha])
                if rst2.returncode != 0:
                    raise RuntimeError(
                        f"git reset --hard {pre_sha[:12]} failed after re-attaching `{reattach_ref}`: "
                        f"{rst2.stderr.strip()}"
                    )

    dirty = get_dirty_paths(repo, ignore_work_dir=True)
    if dirty:
        raise RuntimeError(
            f"worktree still dirty after rollback ({len(dirty)} item(s), e.g. {dirty[0]}). "
            "Next: inspect locked/permission-denied files manually."
        )

    for inflight_p, _ in _inflight_marker_paths(repo):
        inflight_p.unlink(missing_ok=True)
    should_prune = (not has_preflight_only) if prune_pending_refs is None else bool(prune_pending_refs)
    if should_prune:
        _prune_pending_red_refs_for_pre_wave(repo, pre_sha)

    result: dict = {
        "action": "rollback-wave",
        "status": "ROLLED_BACK",
        "pre_wave": pre_sha[:12],
        "squash_msg_removed": removed_squash,
        "worktree_clean": True,
    }

    if rerun_cmd:
        rc, out, timed_out, _spawn_failed = run_shell_command(repo, rerun_cmd, timeout_sec)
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


def _parse_manifest_cmd_list(raw: object, field_name: str) -> list[str | list[str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise RuntimeError(
            f"manifest `{field_name}` must be a list of command strings or argv string arrays."
        )
    out: list[str | list[str]] = []
    for idx, item in enumerate(raw):
        if isinstance(item, str):
            if not item.strip():
                raise RuntimeError(f"manifest `{field_name}[{idx}]` must be a non-empty command string.")
            out.append(item)
        elif isinstance(item, list):
            if not item or not all(isinstance(x, str) for x in item) or not item[0].strip():
                raise RuntimeError(
                    f"manifest `{field_name}[{idx}]` argv array must be a non-empty list of strings."
                )
            out.append(list(item))
        else:
            raise RuntimeError(
                f"manifest `{field_name}[{idx}]` must be a command string or argv string array."
            )
    return out


def _parse_manifest_env(raw: object) -> dict[str, str | None]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RuntimeError("manifest `env` must be an object mapping variable names to strings or null.")
    out: dict[str, str | None] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip():
            raise RuntimeError("manifest `env` keys must be non-empty strings.")
        if v is not None and not isinstance(v, str):
            raise RuntimeError(f"manifest `env[{k!r}]` must be a string or null (to unset).")
        out[k] = v
    return out


def load_manifest(manifest_path: Path) -> tuple[list[dict], dict]:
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

    raw_collect_all = data.get("collect_all_lint")
    if raw_collect_all is not None and not isinstance(raw_collect_all, bool):
        raise RuntimeError("manifest `collect_all_lint` must be a boolean (`true` or `false`).")

    cfg = {
        "lint_cmds": _parse_manifest_cmd_list(data.get("lint_cmds"), "lint_cmds"),
        "test_cmds": _parse_manifest_cmd_list(data.get("test_cmds"), "test_cmds"),
        "env": _parse_manifest_env(data.get("env")),
        "collect_all_lint": raw_collect_all,
    }
    return parsed, cfg


def _load_plan_lock_refs(repo: Path, plan_paths: list[str]) -> tuple[list[str], set[str], list[dict]]:
    refs: list[str] = []
    protected: set[str] = set()
    malformed_violations: list[dict] = []
    repo_res = repo.resolve()
    for raw_p in plan_paths:
        p = Path(raw_p)
        abs_p = p.resolve() if p.is_absolute() else (repo_res / p).resolve()
        if not abs_p.is_file():
            raise RuntimeError(
                f"plan file not found for --locks-from-plan '{raw_p}'. Next: pass a valid plan.md path."
            )
        rel_label = abs_p.relative_to(repo_res).as_posix() if abs_p.is_relative_to(repo_res) else raw_p
        if abs_p.is_relative_to(repo_res):
            protected.add(rel_label)
        shas, malformed = parse_plan_red_locks(abs_p.read_text(encoding="utf-8", errors="replace"))
        if malformed:
            malformed_violations.append(
                {
                    "worker": "(plan)",
                    "code": "MALFORMED_LOCK_ANCHOR",
                    "file": rel_label,
                    "detail": (
                        f"`{rel_label}` contains malformed red-lock anchor(s): {malformed}. "
                        "Omit `[red_lock: ...]` until RED_WAVE commits `<red_sha>`, "
                        "or fix to `[red_lock: <7..40-hex-sha>]`."
                    ),
                }
            )
        for s in shas:
            if s not in refs:
                refs.append(s)
    return refs, protected, malformed_violations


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
            elif status != "D" and new_mode == "160000":
                violations.append(
                    {
                        "worker": worker,
                        "code": "SUBMODULE_FORBIDDEN",
                        "file": rel,
                        "detail": f"`{worker}` added/modified gitlink submodule `{rel}` (mode 160000 forbidden in wave shards)",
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
        # Skip empty squash (already applied); otherwise commit throwaway wip without hooks or GPG signing
        st = run_git(work_repo, ["diff", "--cached", "--quiet"])
        if st.returncode != 0:
            c_proc = run_git(work_repo, ["commit", "--no-verify", "--no-gpg-sign", "-m", f"wip: {worker}"])
            if c_proc.returncode != 0:
                raise RuntimeError(
                    f"failed to create temporary wip commit for `{worker}` ({sha[:12]}): "
                    f"{(c_proc.stderr or c_proc.stdout).strip()[:300]}"
                )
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
        elif status != "D" and new_mode == "160000":
            violations.append(
                {
                    "worker": "(post-merge)",
                    "code": "SUBMODULE_FORBIDDEN",
                    "file": rel,
                    "detail": f"post-merge diff added/modified gitlink submodule `{rel}` (mode 160000 forbidden)",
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
    commands: list[str | list[str]],
    timeout_sec: int,
    *,
    expect_nonzero: bool = False,
    env_overrides: dict[str, str | None] | None = None,
    continue_on_fail: bool = False,
) -> tuple[bool, list[dict], str]:
    checks: list[dict] = []
    log_chunks: list[str] = []
    all_ok = True
    for cmd in commands:
        cmd_disp = _format_cmd_spec(cmd)
        rc, out, timed_out, spawn_failed = run_shell_command(
            cwd, cmd, timeout_sec, env_overrides=env_overrides
        )
        passed = (
            (rc != 0 and not timed_out and not spawn_failed)
            if expect_nonzero
            else (rc == 0 and not timed_out and not spawn_failed)
        )
        log_chunks.append(f"$ {cmd_disp}\n[exit={rc} timed_out={timed_out} spawn_failed={spawn_failed}]\n{out}\n")
        checks.append(
            {
                "command": cmd_disp,
                "exit_code": rc,
                "timed_out": timed_out,
                "spawn_failed": spawn_failed,
                "expected": "non-zero" if expect_nonzero else "0",
                "passed": passed,
                "tail": _tail_lines(out, 10),
            }
        )
        if not passed:
            all_ok = False
            if not continue_on_fail:
                break
    return all_ok, checks, "\n".join(log_chunks)


def _check_blocked_inflight(repo: Path, action: str, wave: str) -> dict | None:
    for inflight_p, marker_label in _inflight_marker_paths(repo):
        if inflight_p.is_file():
            inf = _read_json_dict(inflight_p)
            pre_hint = str(inf.get("pre_wave", "<PRE_WAVE>"))
            return {
                "action": action,
                "wave": wave,
                "status": "BLOCKED",
                "reason": (
                    f"interrupted {marker_label} left `{inflight_p.relative_to(repo).as_posix()}`; "
                    f"run `rollback-wave --pre-wave {pre_hint}` before running `{action}`"
                ),
            }
    return None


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
    collect_all_lint: bool = False,
) -> tuple[int, dict]:
    if wave not in {"skeleton", "red", "green"}:
        raise RuntimeError(f"invalid --wave '{wave}'. Next: use skeleton, red, or green.")

    shards, manifest_cfg = load_manifest(manifest_path)
    if lint_cmds and manifest_cfg["lint_cmds"]:
        raise RuntimeError(
            "cannot combine CLI --lint-cmd with manifest `lint_cmds`. "
            "Next: put lint commands in one place only (manifest `lint_cmds` preferred on Windows)."
        )
    if test_cmds and manifest_cfg["test_cmds"]:
        raise RuntimeError(
            "cannot combine CLI --test-cmd with manifest `test_cmds`. "
            "Next: put test commands in one place only (manifest `test_cmds` preferred on Windows)."
        )
    eff_lint_cmds: list[str | list[str]] = manifest_cfg["lint_cmds"] or list(lint_cmds)
    eff_test_cmds: list[str | list[str]] = manifest_cfg["test_cmds"] or list(test_cmds)
    eff_env: dict[str, str | None] = manifest_cfg["env"]
    eff_collect_all_lint = bool(collect_all_lint) or bool(manifest_cfg["collect_all_lint"])

    if wave == "red" and not confirm_token and not eff_test_cmds:
        raise RuntimeError(
            "red wave Run 1 requires at least one --test-cmd (or manifest `test_cmds`) to verify failing assertions. "
            "Next: pass --test-cmd <cmd> or add `test_cmds` to manifest.json."
        )

    # Pre-validate all argv executables & env overrides BEFORE touching git worktree/HEAD.
    _preflight_command_specs(repo, [*eff_lint_cmds, *eff_test_cmds], eff_env)

    blocked = _check_blocked_inflight(repo, "merge-wave", wave)
    if blocked is not None:
        return 2, blocked
    inflight_p = _red_inflight_path(repo)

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

    plan_lock_refs, extra_protected, plan_malformed = _load_plan_lock_refs(repo, locks_from_plan)
    if plan_malformed:
        return 2, {
            "action": "merge-wave",
            "wave": wave,
            "status": "BOUNCE",
            "pre_wave": pre_sha[:12],
            "violations": plan_malformed,
        }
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

    # RED WAVE: in-place detached-HEAD trial (preserves .gitignore toolchains, NEVER moves branch ref)
    # + refs/kratos/red-pending/* GC pin + manifest/locks/cmds-bound 2-step CONFIRM_TOKEN.
    if wave == "red":
        manifest_hash = _stable_hash(
            [(s["worker"], s["commit"], s["allow"]) for s in resolved_shards]
        )
        locks_hash = _stable_hash(sorted(all_lock_refs))
        lint_hash = _stable_hash(eff_lint_cmds)
        test_hash = _stable_hash(eff_test_cmds)
        env_hash = _stable_hash(eff_env)
        cmds_hash = _stable_hash({"lint": eff_lint_cmds, "test": eff_test_cmds, "env": eff_env})

        if confirm_token:
            tm = TOKEN_RE.match(confirm_token.strip())
            if not tm:
                raise RuntimeError(
                    f"invalid --confirm-token '{confirm_token}'. "
                    "Next: run red wave without --confirm-token first and pass the emitted CONFIRM_TOKEN."
                )
            expected_tree_oid = tm.group(1)
            receipt_p = _red_receipt_path(repo, expected_tree_oid)
            if not receipt_p.is_file():
                return 2, {
                    "action": "merge-wave",
                    "wave": "red",
                    "status": "BOUNCE",
                    "pre_wave": pre_sha[:12],
                    "reason": (
                        f"TOKEN_MISMATCH: missing Run 1 verification receipt for `{expected_tree_oid[:12]}`; "
                        "re-run red wave without --confirm-token"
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
            tree_chk = run_git(repo, ["cat-file", "-t", expected_tree_oid])
            tree_valid = tree_chk.returncode == 0 and tree_chk.stdout.strip() == "tree"
            cur_branch = _current_branch_name(repo)
            cur_branch_ref = _current_branch_ref(repo)
            rec_branch_ref = str(receipt.get("orig_branch_ref", "")).strip()
            if rec_branch_ref:
                branch_ok = rec_branch_ref == cur_branch_ref
            else:
                branch_ok = not receipt.get("orig_branch") or receipt.get("orig_branch") == cur_branch
            expected_pending_ref = _red_pending_ref(expected_tree_oid)
            rec_pending_ref = str(receipt.get("pending_ref", "")).strip()
            pending_ref_ok = (not rec_pending_ref) or (rec_pending_ref == expected_pending_ref)
            # Validate per-source bindings (supports mixing manifest test_cmds + CLI --lint-cmd in Run 1,
            # while still allowing Step 2 to omit CLI flags per integrator.md Step 2 contract).
            if "lint_hash" in receipt and "test_hash" in receipt and "env_hash" in receipt:
                lint_ok_step2 = (
                    (receipt.get("lint_hash") == lint_hash)
                    if (bool(receipt.get("lint_from_manifest")) or bool(eff_lint_cmds))
                    else True
                )
                test_ok_step2 = (
                    (receipt.get("test_hash") == test_hash)
                    if (bool(receipt.get("test_from_manifest")) or bool(eff_test_cmds))
                    else True
                )
                env_ok_step2 = (
                    (receipt.get("env_hash") == env_hash)
                    if (bool(receipt.get("env_from_manifest")) or bool(eff_env))
                    else True
                )
                cmds_ok_step2 = lint_ok_step2 and test_ok_step2 and env_ok_step2
            else:
                cmds_from_manifest_r1 = bool(receipt.get("cmds_from_manifest"))
                has_cmds_r2 = bool(eff_lint_cmds or eff_test_cmds or eff_env)
                cmds_ok_step2 = (
                    (receipt.get("cmds_hash") == cmds_hash)
                    if (cmds_from_manifest_r1 or has_cmds_r2)
                    else True
                )
            if (
                receipt.get("token") != confirm_token.strip()
                or receipt.get("pre_wave") != pre_sha
                or receipt.get("tree_oid") != expected_tree_oid
                or receipt.get("manifest_hash") != manifest_hash
                or receipt.get("locks_hash") != locks_hash
                or not branch_ok
                or not pending_ref_ok
                or not cmds_ok_step2
                or not tree_valid
                or not log_valid
            ):
                return 2, {
                    "action": "merge-wave",
                    "wave": "red",
                    "status": "BOUNCE",
                    "pre_wave": pre_sha[:12],
                    "reason": (
                        "TOKEN_MISMATCH: Run 1 receipt/manifest/locks/log/pre_wave check failed; "
                        "re-run red wave without --confirm-token"
                    ),
                }

            # Token & bindings verified -> acquire O_EXCL sentinel, atomically create single non-merge <red_sha>,
            # and CAS-advance branch ref so concurrent commits are never overwritten.
            if not _acquire_inflight_marker(
                inflight_p,
                {
                    "wave": "red-confirm",
                    "pre_wave": pre_sha,
                    "orig_branch": cur_branch,
                    "orig_branch_ref": cur_branch_ref,
                    "pid": os.getpid(),
                },
            ):
                return 2, {
                    "action": "merge-wave",
                    "wave": "red",
                    "status": "BLOCKED",
                    "reason": (
                        f"concurrent or interrupted RED_WAVE already holds `{inflight_p.relative_to(repo).as_posix()}`; "
                        "wait for completion or run `rollback-wave`"
                    ),
                }
            try:
                ct_proc = run_git(
                    repo,
                    ["-c", "commit.gpgsign=false", "commit-tree", expected_tree_oid, "-p", pre_sha, "-m", commit_msg],
                )
                if ct_proc.returncode != 0:
                    raise RuntimeError(f"git commit-tree failed: {ct_proc.stderr.strip()}")
                red_sha = ct_proc.stdout.strip()
                if cur_branch_ref:
                    upd = run_git(repo, ["update-ref", cur_branch_ref, red_sha, pre_sha])
                    if upd.returncode != 0:
                        raise RuntimeError(
                            f"git update-ref {cur_branch_ref} {red_sha[:12]} {pre_sha[:12]} failed: {upd.stderr.strip()}"
                        )
                    rst = run_git(repo, ["reset", "--hard", red_sha])
                    if rst.returncode != 0:
                        run_git(repo, ["update-ref", cur_branch_ref, pre_sha, red_sha])
                        run_git(repo, ["reset", "--hard", pre_sha])
                        raise RuntimeError(f"git reset --hard {red_sha[:12]} failed: {rst.stderr.strip()}")
                else:
                    cur_head_now = run_git(repo, ["rev-parse", "HEAD"])
                    if cur_head_now.returncode != 0 or cur_head_now.stdout.strip() != pre_sha:
                        raise RuntimeError(
                            f"detached HEAD moved concurrently from `{pre_sha[:12]}`; aborting RED_WAVE commit"
                        )
                    rst = run_git(repo, ["reset", "--hard", red_sha])
                    if rst.returncode != 0:
                        run_git(repo, ["reset", "--hard", pre_sha])
                        raise RuntimeError(f"git reset --hard {red_sha[:12]} failed: {rst.stderr.strip()}")
                # Always delete ONLY the deterministically derived pending ref (never trust receipt["pending_ref"]).
                run_git(repo, ["update-ref", "-d", expected_pending_ref])
                receipt_p.unlink(missing_ok=True)
            finally:
                inflight_p.unlink(missing_ok=True)
            return 0, {
                "action": "merge-wave",
                "wave": "red",
                "status": "PASS",
                "pre_wave": pre_sha[:12],
                "commit": red_sha[:7],
                "commit_full": red_sha,
                "locked_files": sorted({f for s in resolved_shards for f in s["files"]}),
            }

        # RED WAVE Run 1: detach HEAD so branch ref NEVER moves, run checks in-place (preserving
        # .gitignore'd .venv/node_modules/web/dist/target), pin tree_oid ref, then always roll back.
        orig_branch = _current_branch_name(repo)
        orig_branch_ref = _current_branch_ref(repo)
        if not _acquire_inflight_marker(
            inflight_p,
            {
                "wave": "red",
                "pre_wave": pre_sha,
                "orig_branch": orig_branch,
                "orig_branch_ref": orig_branch_ref,
                "pid": os.getpid(),
            },
        ):
            return 2, {
                "action": "merge-wave",
                "wave": "red",
                "status": "BLOCKED",
                "reason": (
                    f"concurrent or interrupted RED_WAVE already holds `{inflight_p.relative_to(repo).as_posix()}`; "
                    "wait for completion or run `rollback-wave`"
                ),
            }
        try:
            det = run_git(repo, ["checkout", "--detach", pre_sha])
            if det.returncode != 0:
                raise RuntimeError(f"failed to detach HEAD for RED_WAVE trial: {det.stderr.strip()}")

            ok_merge, conflict = _apply_shards_squash(repo, resolved_shards)
            if not ok_merge:
                return 2, {
                    "action": "merge-wave",
                    "wave": "red",
                    "status": "CONFLICT",
                    "pre_wave": pre_sha[:12],
                    "conflict": conflict,
                }
            tree_proc = run_git(repo, ["rev-parse", "HEAD^{tree}"])
            if tree_proc.returncode != 0:
                raise RuntimeError(f"failed to read merged tree OID: {tree_proc.stderr.strip()}")
            tree_oid = tree_proc.stdout.strip()

            post_v, red_changed = _post_merge_path_audit(
                repo, pre_sha, resolved_shards, locked_files, extra_protected
            )
            if post_v:
                return 2, {
                    "action": "merge-wave",
                    "wave": "red",
                    "status": "BOUNCE",
                    "pre_wave": pre_sha[:12],
                    "violations": post_v,
                }
            if not red_changed:
                return 2, {
                    "action": "merge-wave",
                    "wave": "red",
                    "status": "BOUNCE",
                    "pre_wave": pre_sha[:12],
                    "reason": f"red wave produced zero net diff against {pre_sha[:12]} (EMPTY_WAVE)",
                }

            pre_cmd_head = run_git(repo, ["rev-parse", "HEAD"]).stdout.strip()
            pre_heads = _snapshot_head_refs(repo)

            lint_ok, lint_checks, lint_log = _run_cmd_sequence(
                repo,
                eff_lint_cmds,
                timeout_sec,
                expect_nonzero=False,
                env_overrides=eff_env,
                continue_on_fail=eff_collect_all_lint,
            )
            if not lint_ok:
                log_path = _write_log(repo, "red-lint", lint_log)
                drifted_sha = _check_branch_drift(repo, orig_branch_ref, pre_sha)
                if drifted_sha:
                    return _branch_drift_payload(
                        action="merge-wave",
                        wave="red",
                        pre_sha=pre_sha,
                        orig_branch=orig_branch,
                        orig_branch_ref=orig_branch_ref,
                        drifted_sha=drifted_sha,
                        checks=lint_checks,
                        log_path=log_path,
                    )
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
                repo, eff_test_cmds, timeout_sec, expect_nonzero=True, env_overrides=eff_env
            )
            full_log = f"{lint_log}\n{test_log}".strip()
            log_path = _write_log(repo, "red-verify", full_log)
            drifted_sha, integrity_issues = _check_post_cmd_integrity(
                repo,
                pre_sha=pre_sha,
                pre_cmd_head=pre_cmd_head,
                pre_cmd_tree=tree_oid,
                orig_branch_ref=orig_branch_ref,
                pre_heads=pre_heads,
            )
            if drifted_sha:
                return _branch_drift_payload(
                    action="merge-wave",
                    wave="red",
                    pre_sha=pre_sha,
                    orig_branch=orig_branch,
                    orig_branch_ref=orig_branch_ref,
                    drifted_sha=drifted_sha,
                    checks=[*lint_checks, *test_checks],
                    log_path=log_path,
                )
            if not test_ok:
                any_spawn_fail = any(c.get("spawn_failed") for c in test_checks)
                reason = (
                    "red wave test command failed to spawn (missing executable — NOT a valid red test)"
                    if any_spawn_fail
                    else "red wave test exited 0 (unexpected green) or timed out"
                )
                return 2, {
                    "action": "merge-wave",
                    "wave": "red",
                    "status": "BOUNCE",
                    "pre_wave": pre_sha[:12],
                    "reason": reason,
                    "checks": [*lint_checks, *test_checks],
                    "log_path": str(log_path),
                }
            if integrity_issues:
                return 2, {
                    "action": "merge-wave",
                    "wave": "red",
                    "status": "BOUNCE",
                    "pre_wave": pre_sha[:12],
                    "reason": (
                        "red wave gate commands mutated git HEAD, refs, or tree "
                        f"({'; '.join(integrity_issues)}; forbidden)"
                    ),
                    "checks": [*lint_checks, *test_checks],
                    "log_path": str(log_path),
                }
            red_tracked_dirty = get_dirty_paths(repo, ignore_work_dir=True, tracked_only=True)
            if red_tracked_dirty:
                return 2, {
                    "action": "merge-wave",
                    "wave": "red",
                    "status": "BOUNCE",
                    "pre_wave": pre_sha[:12],
                    "reason": (
                        f"red wave gate commands mutated tracked files or index ({red_tracked_dirty[0]}); "
                        "rolled back cleanly"
                    ),
                    "checks": [*lint_checks, *test_checks],
                    "log_path": str(log_path),
                }

            # Pin a single-parent anchor commit directly under `pre_sha` so multi-shard waves
            # are always discoverable and prunable by `_prune_pending_red_refs_for_pre_wave`.
            pin_ct = run_git(
                repo,
                ["-c", "commit.gpgsign=false", "commit-tree", tree_oid, "-p", pre_sha, "-m", "kratos-red-pending"],
            )
            if pin_ct.returncode != 0:
                raise RuntimeError(f"failed to create pending red anchor commit: {pin_ct.stderr.strip()}")
            pending_ref = _red_pending_ref(tree_oid)
            pin = run_git(repo, ["update-ref", pending_ref, pin_ct.stdout.strip()])
            if pin.returncode != 0:
                raise RuntimeError(f"failed to pin pending red ref `{pending_ref}`: {pin.stderr.strip()}")
            _prune_pending_red_refs_for_pre_wave(repo, pre_sha, keep_ref=pending_ref)
            log_hash = hashlib.sha256(log_path.read_bytes()).hexdigest()[:16]
            token = f"{tree_oid}:{log_hash}"
            receipt_p = _red_receipt_path(repo, tree_oid)
            receipt_p.write_text(
                json.dumps(
                    {
                        "pre_wave": pre_sha,
                        "orig_branch": orig_branch,
                        "orig_branch_ref": orig_branch_ref,
                        "tree_oid": tree_oid,
                        "log_hash": log_hash,
                        "log_path": str(log_path),
                        "token": token,
                        "manifest_hash": manifest_hash,
                        "locks_hash": locks_hash,
                        "cmds_hash": cmds_hash,
                        "lint_hash": lint_hash,
                        "test_hash": test_hash,
                        "env_hash": env_hash,
                        "lint_from_manifest": bool(manifest_cfg["lint_cmds"]),
                        "test_from_manifest": bool(manifest_cfg["test_cmds"]),
                        "env_from_manifest": bool(manifest_cfg["env"]),
                        "cmds_from_manifest": bool(
                            manifest_cfg["lint_cmds"] or manifest_cfg["test_cmds"] or manifest_cfg["env"]
                        ),
                        "pending_ref": pending_ref,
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
                    f'then re-run with `--wave red --confirm-token {token} --message "<commit-msg>"` to commit `<red_sha>`.'
                ),
            }
        finally:
            # Never prune pending refs on a failed retry (preserves an earlier valid in-flight token);
            # stale pending refs are pruned on successful Run 1 replacement, explicit rollback-wave, or next wave commit.
            rollback_wave(
                repo,
                pre_sha,
                orig_branch=orig_branch,
                orig_branch_ref=orig_branch_ref,
                prune_pending_refs=False,
                force_detach_on_mismatch=True,
                preserve_concurrent_branch=True,
                trust_caller_state=True,
            )

    # SKELETON & GREEN WAVES: detached-HEAD trial + atomic O_EXCL wave-inflight.json sentinel so SIGKILL/OOM
    # can NEVER pollute the active branch with `wip:` commits, and gate commands cannot sneak commits/branches.
    orig_branch = _current_branch_name(repo)
    orig_branch_ref = _current_branch_ref(repo)
    wave_inflight_p = _wave_inflight_path(repo)
    if not _acquire_inflight_marker(
        wave_inflight_p,
        {
            "action": "merge-wave",
            "wave": wave,
            "pre_wave": pre_sha,
            "orig_branch": orig_branch,
            "orig_branch_ref": orig_branch_ref,
            "pid": os.getpid(),
        },
    ):
        return 2, {
            "action": "merge-wave",
            "wave": wave,
            "status": "BLOCKED",
            "reason": (
                f"concurrent or interrupted WAVE already holds `{wave_inflight_p.relative_to(repo).as_posix()}`; "
                "wait for completion or run `rollback-wave`"
            ),
        }
    committed_final = False
    try:
        det = run_git(repo, ["checkout", "--detach", pre_sha])
        if det.returncode != 0:
            raise RuntimeError(f"failed to detach HEAD for {wave} wave: {det.stderr.strip()}")

        ok_merge, conflict = _apply_shards_squash(repo, resolved_shards)
        if not ok_merge:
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
            return 2, {
                "action": "merge-wave",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "violations": post_v,
            }
        if not wave_changed:
            return 2, {
                "action": "merge-wave",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "reason": f"{wave} wave produced zero net diff against {pre_sha[:12]} (EMPTY_WAVE)",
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
                ignore_inflight_markers={"wave-inflight.json"},
                ignore_work_untracked=True,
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
                    return 2, {
                        "action": "merge-wave",
                        "wave": "green",
                        "status": "BOUNCE",
                        "pre_wave": pre_sha[:12],
                        "reason": "verify_scope flagged locked-test or protocol-gate violation before build",
                        "red_flags": blocking_flags,
                    }

        pre_cmd_head = run_git(repo, ["rev-parse", "HEAD"]).stdout.strip()
        pre_cmd_tree_proc = run_git(repo, ["rev-parse", "HEAD^{tree}"])
        if pre_cmd_tree_proc.returncode != 0:
            raise RuntimeError(f"failed to read merged tree OID: {pre_cmd_tree_proc.stderr.strip()}")
        pre_cmd_tree = pre_cmd_tree_proc.stdout.strip()
        pre_heads = _snapshot_head_refs(repo)

        lint_ok, lint_checks, lint_log = _run_cmd_sequence(
            repo,
            eff_lint_cmds,
            timeout_sec,
            expect_nonzero=False,
            env_overrides=eff_env,
            continue_on_fail=eff_collect_all_lint,
        )
        if lint_ok:
            test_ok, test_checks, test_log = _run_cmd_sequence(
                repo,
                eff_test_cmds,
                timeout_sec,
                expect_nonzero=False,
                env_overrides=eff_env,
                continue_on_fail=False,
            )
        else:
            test_ok, test_checks, test_log = False, [], ""
        cmds_ok = lint_ok and (test_ok if eff_test_cmds else True)
        checks = [*lint_checks, *test_checks]
        cmd_log = "\n".join(c for c in (lint_log, test_log) if c)
        log_path = _write_log(repo, wave, cmd_log) if (eff_lint_cmds or eff_test_cmds) else None

        drifted_sha, integrity_issues = _check_post_cmd_integrity(
            repo,
            pre_sha=pre_sha,
            pre_cmd_head=pre_cmd_head,
            pre_cmd_tree=pre_cmd_tree,
            orig_branch_ref=orig_branch_ref,
            pre_heads=pre_heads,
        )
        if drifted_sha:
            return _branch_drift_payload(
                action="merge-wave",
                wave=wave,
                pre_sha=pre_sha,
                orig_branch=orig_branch,
                orig_branch_ref=orig_branch_ref,
                drifted_sha=drifted_sha,
                checks=checks,
                log_path=log_path,
            )

        if not cmds_ok:
            reason = (
                f"{wave} wave lint gate failed (skipped {len(eff_test_cmds)} test command(s); rolled back cleanly to {pre_sha[:12]})"
                if (not lint_ok and eff_test_cmds)
                else f"{wave} wave gate command failed (rolled back cleanly to {pre_sha[:12]})"
            )
            return 2, {
                "action": "merge-wave",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "reason": reason,
                "checks": checks,
                "log_path": str(log_path) if log_path else None,
            }

        if integrity_issues:
            return 2, {
                "action": "merge-wave",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "reason": (
                    "gate commands mutated HEAD, git refs, or committed tree during wave verification "
                    f"({'; '.join(integrity_issues)}; forbidden; rolled back cleanly to {pre_sha[:12]})"
                ),
                "checks": checks,
                "log_path": str(log_path) if log_path else None,
            }

        post_dirty = get_dirty_paths(repo, ignore_work_dir=True)
        if post_dirty:
            return 2, {
                "action": "merge-wave",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "reason": f"gate commands left dirty worktree ({post_dirty[0]}); rolled back cleanly",
                "log_path": str(log_path) if log_path else None,
            }

        # Atomically create single non-merge commit from audited pre_cmd_tree and CAS-advance branch ref.
        ct_proc = run_git(
            repo,
            ["-c", "commit.gpgsign=false", "commit-tree", pre_cmd_tree, "-p", pre_sha, "-m", commit_msg],
        )
        if ct_proc.returncode != 0:
            raise RuntimeError(f"git commit-tree failed: {ct_proc.stderr.strip()}")
        final_sha = ct_proc.stdout.strip()
        if orig_branch_ref:
            upd = run_git(repo, ["update-ref", orig_branch_ref, final_sha, pre_sha])
            if upd.returncode != 0:
                raise RuntimeError(
                    f"git update-ref {orig_branch_ref} {final_sha[:12]} {pre_sha[:12]} failed: {upd.stderr.strip()}"
                )
            try:
                _reattach_branch_if_needed(repo, orig_branch, orig_branch_ref=orig_branch_ref)
            except BaseException:
                run_git(repo, ["update-ref", orig_branch_ref, pre_sha, final_sha])
                raise
        else:
            rst = run_git(repo, ["reset", "--hard", final_sha])
            if rst.returncode != 0:
                raise RuntimeError(f"git reset --hard {final_sha[:12]} failed: {rst.stderr.strip()}")
        committed_final = True
        wave_inflight_p.unlink(missing_ok=True)
        _prune_pending_red_refs_for_pre_wave(repo, pre_sha)
    finally:
        if not committed_final:
            rollback_wave(
                repo,
                pre_sha,
                orig_branch=orig_branch,
                orig_branch_ref=orig_branch_ref,
                prune_pending_refs=False,
                force_detach_on_mismatch=True,
                preserve_concurrent_branch=True,
                trust_caller_state=True,
            )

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


def preflight_wave(
    repo: Path,
    *,
    wave: str,
    manifest_path: Path,
    lint_cmds: list[str],
    test_cmds: list[str],
    locked_from: list[str],
    locks_from_plan: list[str],
    timeout_sec: int,
    collect_all_lint: bool = False,
) -> tuple[int, dict]:
    """Non-committing detached-HEAD preflight for 1..K arrived shards on warm inherit cache."""
    if wave not in {"skeleton", "red", "green"}:
        raise RuntimeError(f"invalid --wave '{wave}'. Next: use skeleton, red, or green.")

    shards, manifest_cfg = load_manifest(manifest_path)
    if lint_cmds and manifest_cfg["lint_cmds"]:
        raise RuntimeError(
            "cannot combine CLI --lint-cmd with manifest `lint_cmds`. "
            "Next: put lint commands in one place only (manifest `lint_cmds` preferred on Windows)."
        )
    if test_cmds and manifest_cfg["test_cmds"]:
        raise RuntimeError(
            "cannot combine CLI --test-cmd with manifest `test_cmds`. "
            "Next: put test commands in one place only (manifest `test_cmds` preferred on Windows)."
        )
    eff_lint_cmds: list[str | list[str]] = manifest_cfg["lint_cmds"] or list(lint_cmds)
    eff_test_cmds: list[str | list[str]] = manifest_cfg["test_cmds"] or list(test_cmds)
    eff_env: dict[str, str | None] = manifest_cfg["env"]
    eff_collect_all = (
        True
        if collect_all_lint
        else (True if manifest_cfg["collect_all_lint"] is None else bool(manifest_cfg["collect_all_lint"]))
    )

    _preflight_command_specs(repo, [*eff_lint_cmds, *eff_test_cmds], eff_env)

    blocked = _check_blocked_inflight(repo, "preflight", wave)
    if blocked is not None:
        return 2, blocked

    dirty = get_dirty_paths(repo, ignore_work_dir=True)
    if dirty:
        return 2, {
            "action": "preflight",
            "wave": wave,
            "status": "BLOCKED",
            "reason": f"worktree is dirty ({len(dirty)} uncommitted item(s), e.g. {dirty[0]})",
        }

    head_proc = run_git(repo, ["rev-parse", "--verify", "HEAD^{commit}"])
    if head_proc.returncode != 0:
        raise RuntimeError("HEAD is unborn. Next: create an initial commit first.")
    pre_sha = head_proc.stdout.strip()

    plan_lock_refs, extra_protected, plan_malformed = _load_plan_lock_refs(repo, locks_from_plan)
    if plan_malformed:
        return 2, {
            "action": "preflight",
            "wave": wave,
            "status": "BOUNCE",
            "pre_wave": pre_sha[:12],
            "violations": plan_malformed,
        }
    all_lock_refs = list(dict.fromkeys([*locked_from, *plan_lock_refs]))
    locked_files = collect_locked_files(repo, all_lock_refs, run_git) if all_lock_refs else set()

    resolved_shards, violations = _preflight_shards(
        repo, pre_sha, shards, locked_files, extra_protected
    )
    if violations:
        return 2, {
            "action": "preflight",
            "wave": wave,
            "status": "BOUNCE",
            "pre_wave": pre_sha[:12],
            "violations": violations,
        }

    orig_branch = _current_branch_name(repo)
    orig_branch_ref = _current_branch_ref(repo)
    inflight_p = _preflight_inflight_path(repo)
    if not _acquire_inflight_marker(
        inflight_p,
        {
            "action": "preflight",
            "wave": wave,
            "pre_wave": pre_sha,
            "orig_branch": orig_branch,
            "orig_branch_ref": orig_branch_ref,
            "pid": os.getpid(),
        },
    ):
        return 2, {
            "action": "preflight",
            "wave": wave,
            "status": "BLOCKED",
            "reason": (
                f"concurrent or interrupted preflight already holds `{inflight_p.relative_to(repo).as_posix()}`; "
                "wait for completion or run `rollback-wave`"
            ),
        }
    try:
        det = run_git(repo, ["checkout", "--detach", pre_sha])
        if det.returncode != 0:
            raise RuntimeError(f"failed to detach HEAD for preflight trial: {det.stderr.strip()}")

        ok_merge, conflict = _apply_shards_squash(repo, resolved_shards)
        if not ok_merge:
            return 2, {
                "action": "preflight",
                "wave": wave,
                "status": "CONFLICT",
                "pre_wave": pre_sha[:12],
                "conflict": conflict,
            }

        post_v, wave_changed = _post_merge_path_audit(
            repo, pre_sha, resolved_shards, locked_files, extra_protected
        )
        if post_v:
            return 2, {
                "action": "preflight",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "violations": post_v,
            }
        if not wave_changed:
            return 2, {
                "action": "preflight",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "reason": f"preflight produced zero net diff against {pre_sha[:12]} (EMPTY_WAVE)",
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
                ignore_inflight_markers={"preflight-inflight.json"},
                ignore_work_untracked=True,
            )
            if scope_rep["red_flags"]:
                blocking_flags: list[dict] = []
                for rf in scope_rep["red_flags"]:
                    rf_file = _norm_repo_path(str(rf.get("file", "")))
                    rf_key = rf_file.lower() if os.name == "nt" else rf_file
                    rf_lock = str(rf.get("locked_from", "")).strip()
                    if rf.get("type") == "LOCKED_TEST_MODIFIED" and rf_file and rf_key not in wave_changed and rf_lock:
                        pre_diff = run_git(
                            repo,
                            ["diff", "--raw", "--no-renames", rf_lock, pre_sha, "--", rf_file],
                        )
                        if pre_diff.returncode == 0 and pre_diff.stdout.strip():
                            pre_wave_locked_notices.append(rf)
                            continue
                    blocking_flags.append(rf)
                if blocking_flags:
                    return 2, {
                        "action": "preflight",
                        "wave": wave,
                        "status": "BOUNCE",
                        "pre_wave": pre_sha[:12],
                        "reason": "verify_scope flagged locked-test or protocol-gate violation during preflight",
                        "red_flags": blocking_flags,
                    }

        pre_cmd_head = run_git(repo, ["rev-parse", "HEAD"]).stdout.strip()
        pre_cmd_tree = run_git(repo, ["rev-parse", "HEAD^{tree}"]).stdout.strip()
        pre_heads = _snapshot_head_refs(repo)
        shard_workers = [s["worker"] for s in resolved_shards]

        lint_ok, lint_checks, lint_log = _run_cmd_sequence(
            repo,
            eff_lint_cmds,
            timeout_sec,
            expect_nonzero=False,
            env_overrides=eff_env,
            continue_on_fail=eff_collect_all,
        )
        if not lint_ok:
            log_path = _write_log(repo, f"preflight-{wave}-lint", lint_log)
            drifted_sha = _check_branch_drift(repo, orig_branch_ref, pre_sha)
            if drifted_sha:
                return _branch_drift_payload(
                    action="preflight",
                    wave=wave,
                    pre_sha=pre_sha,
                    orig_branch=orig_branch,
                    orig_branch_ref=orig_branch_ref,
                    drifted_sha=drifted_sha,
                    checks=lint_checks,
                    log_path=log_path,
                    shards=shard_workers,
                )
            reason = (
                f"preflight {wave} lint gate failed (skipped {len(eff_test_cmds)} test command(s); HEAD unchanged at {pre_sha[:12]})"
                if eff_test_cmds
                else f"preflight {wave} lint gate failed (HEAD unchanged at {pre_sha[:12]})"
            )
            return 2, {
                "action": "preflight",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "head_unchanged": pre_sha[:12],
                "shards": shard_workers,
                "reason": reason,
                "checks": lint_checks,
                "log_path": str(log_path),
            }

        test_ok = True
        test_checks: list[dict] = []
        test_log = ""
        if eff_test_cmds:
            expect_nz = wave == "red"
            test_ok, test_checks, test_log = _run_cmd_sequence(
                repo,
                eff_test_cmds,
                timeout_sec,
                expect_nonzero=expect_nz,
                env_overrides=eff_env,
                continue_on_fail=eff_collect_all,
            )

        checks = [*lint_checks, *test_checks]
        cmd_log = "\n".join(c for c in (lint_log, test_log) if c)
        log_path = _write_log(repo, f"preflight-{wave}", cmd_log) if (eff_lint_cmds or eff_test_cmds) else None

        drifted_sha, integrity_issues = _check_post_cmd_integrity(
            repo,
            pre_sha=pre_sha,
            pre_cmd_head=pre_cmd_head,
            pre_cmd_tree=pre_cmd_tree,
            orig_branch_ref=orig_branch_ref,
            pre_heads=pre_heads,
        )
        if drifted_sha:
            return _branch_drift_payload(
                action="preflight",
                wave=wave,
                pre_sha=pre_sha,
                orig_branch=orig_branch,
                orig_branch_ref=orig_branch_ref,
                drifted_sha=drifted_sha,
                checks=checks,
                log_path=log_path,
                shards=shard_workers,
            )

        if not test_ok:
            if wave == "red":
                any_spawn_fail = any(c.get("spawn_failed") for c in test_checks)
                reason = (
                    "preflight red test command failed to spawn (missing executable — NOT a valid red test)"
                    if any_spawn_fail
                    else "preflight red test exited 0 (unexpected green) or timed out"
                )
            else:
                reason = f"preflight {wave} test command failed (HEAD unchanged at {pre_sha[:12]})"
            return 2, {
                "action": "preflight",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "head_unchanged": pre_sha[:12],
                "shards": shard_workers,
                "reason": reason,
                "checks": checks,
                "log_path": str(log_path) if log_path else None,
            }

        if integrity_issues:
            return 2, {
                "action": "preflight",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "head_unchanged": pre_sha[:12],
                "shards": shard_workers,
                "reason": (
                    "preflight gate commands mutated HEAD, git refs, or committed tree "
                    f"({'; '.join(integrity_issues)}; forbidden); rolled back cleanly"
                ),
                "checks": checks,
                "log_path": str(log_path) if log_path else None,
            }
        post_dirty = get_dirty_paths(repo, ignore_work_dir=True, tracked_only=(wave == "red"))
        if post_dirty:
            dirty_kind = "mutated tracked files or index" if wave == "red" else "left dirty worktree"
            return 2, {
                "action": "preflight",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "head_unchanged": pre_sha[:12],
                "shards": shard_workers,
                "reason": f"preflight gate commands {dirty_kind} ({post_dirty[0]}); rolled back cleanly",
                "checks": checks,
                "log_path": str(log_path) if log_path else None,
            }

        res: dict = {
            "action": "preflight",
            "wave": wave,
            "status": "PREFLIGHT_PASS",
            "pre_wave": pre_sha[:12],
            "head_unchanged": pre_sha[:12],
            "shards": shard_workers,
            "checks": checks,
            "log_path": str(log_path) if log_path else None,
            "next": (
                "Diagnostic only (HEAD unchanged, no commit created); "
                "run `merge-wave` once all wave shards are ready."
            ),
        }
        if pre_wave_locked_notices:
            res["pre_wave_locked_notices"] = pre_wave_locked_notices
        return 0, res
    finally:
        rollback_wave(
            repo,
            pre_sha,
            orig_branch=orig_branch,
            orig_branch_ref=orig_branch_ref,
            prune_pending_refs=False,
            force_detach_on_mismatch=True,
            preserve_concurrent_branch=True,
            trust_caller_state=True,
        )


def render_summary(data: dict) -> str:
    ctx = " ".join(p for p in (data.get("action", ""), data.get("wave", "")) if p)
    lines = [f"STATUS: {data['status']} ({ctx})" if ctx else f"STATUS: {data['status']}"]
    if data.get("pre_wave"):
        lines.append(f"PRE_WAVE: {data['pre_wave']}")
    if data.get("branch_drifted_to"):
        lines.append(f"BRANCH_DRIFTED_TO: {data['branch_drifted_to']} (preserved; inspect git diff!)")
    if data.get("head_unchanged"):
        lines.append(f"HEAD_UNCHANGED: {data['head_unchanged']} (diagnostic only; not committed)")
    if data.get("shards"):
        lines.append(f"SHARDS ({len(data['shards'])}): {', '.join(data['shards'][:8])}")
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
    checks_all = data.get("checks", [])
    if len(checks_all) <= 4:
        checks_to_show = checks_all
        omitted_passing = 0
    else:
        must_show = [c for c in checks_all if (not c["passed"] or c["expected"] == "non-zero")]
        passing_only = [c for c in checks_all if c["passed"] and c["expected"] != "non-zero"]
        kept_passing = passing_only[:2]
        omitted_passing = len(passing_only) - len(kept_passing)
        checks_to_show = [*kept_passing, *must_show]
    for chk in checks_to_show:
        state = "OK" if chk["passed"] else "FAIL"
        lines.append(f"CHECK [{state} exit={chk['exit_code']}]: {chk['command']}")
        if (not chk["passed"] or chk["expected"] == "non-zero") and chk.get("tail"):
            for tl in chk["tail"][-8:]:
                lines.append(f"  | {tl[:140]}")
    if omitted_passing > 0:
        lines.append(f"CHECKS_OMITTED: {omitted_passing} additional passing check(s) (see LOG)")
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
    pm.add_argument(
        "--collect-all-lint",
        action="store_true",
        help="Run all lint_cmds without stopping on first failure so multi-shard waves bounce all errors at once (still skips test_cmds and never commits on failure)",
    )
    pm.add_argument("--timeout", type=int, default=300, help="Per-command timeout in seconds (default: 300)")
    pm.add_argument("--json", action="store_true", help="Emit machine-readable JSON")

    pf = sub.add_parser(
        "preflight",
        help="Non-committing detached-HEAD preflight for 1..K arrived shards on warm inherit cache (always rolls back)",
    )
    pf.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    pf.add_argument("--wave", default="green", choices=("skeleton", "red", "green"), help="Wave mode (default: green)")
    pf.add_argument("--manifest", required=True, help="JSON manifest path with 1..K immutable shard commit SHAs")
    pf.add_argument("--lint-cmd", action="append", default=[], help="Static/lint command (must exit 0; repeatable)")
    pf.add_argument("--test-cmd", action="append", default=[], help="Scoped test command (green/skeleton=exit 0, red=exit != 0; repeatable)")
    pf.add_argument("--locked-from", action="append", default=[], help="Existing red-lock commit SHA (repeatable)")
    pf.add_argument("--locks-from-plan", action="append", default=[], help="Read-only plan.md path for [red_lock] discovery")
    pf.add_argument(
        "--collect-all-lint",
        action="store_true",
        help="Run all lint_cmds (and all test_cmds once lint passes) without stopping on first failure; default true in preflight unless manifest sets collect_all_lint=false",
    )
    pf.add_argument("--timeout", type=int, default=300, help="Per-command timeout in seconds (default: 300)")
    pf.add_argument("--json", action="store_true", help="Emit machine-readable JSON")

    pr = sub.add_parser("rollback-wave", help="Idempotently reset to <PRE_WAVE>, delete SQUASH_MSG, clean except .work/")
    pr.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    pr.add_argument("--pre-wave", required=True, help="Commit SHA to restore")
    pr.add_argument("--rerun-cmd", default="", help="Optional command to run once on clean <PRE_WAVE> for baseline fact check")
    pr.add_argument(
        "--prune-pending-refs",
        action="store_true",
        help="Force-prune refs/kratos/red-pending/* even when recovering from a preflight-only interruption",
    )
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
                prune_pending_refs=True if args.prune_pending_refs else None,
            )
            rc = 0
        elif args.subcommand == "preflight":
            rc, data = preflight_wave(
                repo_root,
                wave=args.wave,
                manifest_path=Path(args.manifest),
                lint_cmds=args.lint_cmd,
                test_cmds=args.test_cmd,
                locked_from=args.locked_from,
                locks_from_plan=args.locks_from_plan,
                timeout_sec=args.timeout,
                collect_all_lint=args.collect_all_lint,
            )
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
                collect_all_lint=args.collect_all_lint,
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
