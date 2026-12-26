"""Cross-OS subprocess execution, Win32 Job Object tree reaping, BatBadBut guard, and log helpers."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import uuid

WINDOWS_BATCH_SUFFIXES: frozenset[str] = frozenset({".cmd", ".bat", ".btm"})
_WIN_CMD_NOT_FOUND_RE = re.compile(
    r"(?:is not recognized as an internal or external command|不是内部或外部命令)",
    re.IGNORECASE,
)


def decode_process_output(raw: bytes) -> str:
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


def kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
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


def build_command_env(env_overrides: dict[str, str | None] | None) -> dict[str, str] | None:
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


def format_cmd_spec(spec: str | list[str]) -> str:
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
    eff_env = build_command_env(env_overrides)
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


def preflight_command_specs(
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
    env = build_command_env(env_overrides)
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
            cmd_disp = format_cmd_spec(command)
            return 127, f"[kratos_ctl] failed to spawn command `{cmd_disp}`: {exc}\n", False, True

        _win32_assign_and_close_job(job, proc, close=False)
        try:
            out_bytes, _ = proc.communicate(timeout=timeout_sec)
            out_text = decode_process_output(out_bytes)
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
            kill_process_tree(proc)
            try:
                out_bytes, _ = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                out_bytes = b""
            text = out_bytes.decode("utf-8", errors="replace")
            cmd_disp = format_cmd_spec(command)
            return (
                124,
                f"{text}\n[kratos_ctl] command timed out after {timeout_sec}s: {cmd_disp}\n",
                True,
                False,
            )
    finally:
        if os.name == "nt":
            _win32_assign_and_close_job(job, None, close=True)
        elif proc is not None:
            kill_process_tree(proc)


def write_log(repo: Path, prefix: str, body: str) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    log_dir = repo / ".work" / "integrator"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{prefix}-{ts}-{uuid.uuid4().hex[:6]}.log"
    log_path.write_text(body, encoding="utf-8", errors="replace")
    return log_path


def tail_lines(text: str, limit: int = 10) -> list[str]:
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    return lines[-limit:] if len(lines) > limit else lines


def run_cmd_sequence(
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
        cmd_disp = format_cmd_spec(cmd)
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
                "tail": tail_lines(out, 10),
            }
        )
        if not passed:
            all_ok = False
            if not continue_on_fail:
                break
    return all_ok, checks, "\n".join(log_chunks)
