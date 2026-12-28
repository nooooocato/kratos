#!/usr/bin/env python3
"""Shared pure-stdlib git & CLI test fixtures for Kratos unit and red-team suites."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
KRATOS_CTL_SCRIPT = SCRIPTS_DIR / "kratos_ctl.py"
VERIFY_SCOPE_SCRIPT = SCRIPTS_DIR / "verify_scope.py"
DRIFT_RADAR_SCRIPT = SCRIPTS_DIR / "drift_radar.py"

_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_FAST_GIT_CONFIG = (
    "\n[user]\n"
    "\temail = test@kratos.local\n"
    "\tname = Kratos Test\n"
    "[core]\n"
    "\tfsync = none\n"
    "[gc]\n"
    "\tauto = 0\n"
)


def clean_git_env() -> dict[str, str]:
    """Strip GIT_* variables so tests stay isolated inside git hooks."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def run_git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=clean_git_env(),
        check=True,
    )
    return proc.stdout.strip()


def init_repo(repo: Path) -> None:
    """Initialize a fast isolated test repo without sample hooks or fsync stalls."""
    run_git(repo, "init", "--template=")
    cfg_path = repo / ".git" / "config"
    with cfg_path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(_FAST_GIT_CONFIG)


def _read_head_sha(repo: Path) -> str:
    """Fast path reading loose HEAD ref; falls back to `git rev-parse HEAD`."""
    git_dir = repo / ".git"
    head_file = git_dir / "HEAD"
    try:
        raw = head_file.read_text(encoding="utf-8").strip()
        if raw.startswith("ref: "):
            ref_path = git_dir / raw[5:].strip()
            if ref_path.is_file():
                sha = ref_path.read_text(encoding="utf-8").strip()
                if _HEX40_RE.match(sha):
                    return sha
        elif _HEX40_RE.match(raw):
            return raw
    except OSError:
        pass
    return run_git(repo, "rev-parse", "HEAD")


def _read_current_branch(repo: Path) -> str:
    """Fast path reading symbolic branch name; falls back to `git symbolic-ref HEAD`."""
    head_file = repo / ".git" / "HEAD"
    try:
        raw = head_file.read_text(encoding="utf-8").strip()
        if raw.startswith("ref: refs/heads/"):
            return raw[len("ref: refs/heads/") :].strip()
    except OSError:
        pass
    orig_ref = run_git(repo, "symbolic-ref", "HEAD")
    return orig_ref[len("refs/heads/") :] if orig_ref.startswith("refs/heads/") else orig_ref


def commit_files(repo: Path, files: dict[str, str], msg: str) -> str:
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-m", msg)
    return _read_head_sha(repo)


def commit_file(repo: Path, rel: str, content: str, msg: str = "update") -> str:
    return commit_files(repo, {rel: content}, msg)


def make_shard_commit(repo: Path, base_sha: str, branch: str, files: dict[str, str], msg: str) -> str:
    orig_branch = _read_current_branch(repo)
    run_git(repo, "checkout", "-b", branch, base_sha)
    sha = commit_files(repo, files, msg)
    run_git(repo, "switch", orig_branch)
    return sha


def run_ctl(repo: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(KRATOS_CTL_SCRIPT), *extra, "--repo", str(repo)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=clean_git_env(),
        check=False,
    )


def run_scope(repo: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(VERIFY_SCOPE_SCRIPT), "--repo", str(repo), *extra],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=clean_git_env(),
        check=False,
    )


def run_radar(repo: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(DRIFT_RADAR_SCRIPT), "--repo", str(repo), *extra],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=clean_git_env(),
        check=False,
    )


def run_cli(script: Path, repo: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(script), "--repo", str(repo), *extra],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=clean_git_env(),
        check=False,
    )


def write_manifest(directory: Path, name: str, shards: list[dict]) -> Path:
    p = directory / name
    p.write_text(json.dumps({"shards": shards}, indent=2), encoding="utf-8")
    return p
