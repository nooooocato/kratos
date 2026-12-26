#!/usr/bin/env python3
"""Shared fixtures for `hooks/kratos_hook.py` unit & red-team tests."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOK_SCRIPT = REPO_ROOT / "hooks" / "kratos_hook.py"
HOOKS_JSON = REPO_ROOT / "hooks.json"


def load_hook_module(name: str = "kratos_hook_mod") -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, HOOK_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_hook(
    payload: object,
    *,
    raw_stdin: bytes | str | None = None,
    disable_utf8_mode: bool = False,
    extra_env: dict[str, str | None] | None = None,
) -> tuple[int, dict]:
    if raw_stdin is not None:
        stdin_bytes = raw_stdin.encode("utf-8") if isinstance(raw_stdin, str) else raw_stdin
    else:
        stdin_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    cmd = [sys.executable, "-B", "-S"]
    env = os.environ.copy()
    if disable_utf8_mode:
        cmd.extend(["-X", "utf8=0"])
        env["PYTHONUTF8"] = "0"
    if extra_env:
        for k, v in extra_env.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    cmd.append(str(HOOK_SCRIPT))

    proc = subprocess.run(
        cmd,
        input=stdin_bytes,
        capture_output=True,
        cwd=str(REPO_ROOT),
        env=env,
        check=False,
    )
    out = json.loads(proc.stdout.decode("utf-8"))
    return proc.returncode, out


def make_kratos_ws(root: Path, name: str = "biz-repo") -> Path:
    ws = root / name
    (ws / ".git").mkdir(parents=True, exist_ok=True)
    (ws / "kratos").mkdir(parents=True, exist_ok=True)
    (ws / "kratos" / "PROTOCOL.md").write_text("# Kratos\n", encoding="utf-8")
    return ws


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
