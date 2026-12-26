"""Core pure-stdlib Git runner, path normalization, and LF-splitting helpers."""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
from typing import NamedTuple

EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")

_GIT_ENV_STRIP = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    }
)


class GitResult(NamedTuple):
    returncode: int
    stdout: str
    stderr: str


def split_lf_lines(text: str) -> list[str]:
    """Split strictly on LF (matching git hunk counting), stripping at most one trailing CR."""
    if not text:
        return []
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [ln[:-1] if ln.endswith("\r") else ln for ln in lines]


def _clean_git_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _GIT_ENV_STRIP}


def run_git(repo: Path, args: list[str], *, input_bytes: bytes | None = None) -> GitResult:
    try:
        proc = subprocess.run(
            [
                "git",
                "-c",
                "core.quotepath=false",
                "-c",
                "core.longpaths=true",
                "-c",
                "diff.suppressBlankEmpty=false",
                "-C",
                str(repo),
                *args,
            ],
            input=input_bytes,
            capture_output=True,
            env=_clean_git_env(),
            timeout=20,
            check=False,
        )
        return GitResult(
            returncode=proc.returncode,
            stdout=proc.stdout.decode("utf-8", errors="replace"),
            stderr=proc.stderr.decode("utf-8", errors="replace"),
        )
    except FileNotFoundError as exc:
        if getattr(exc, "winerror", None) == 206:
            raise RuntimeError(
                f"git {' '.join(args[:2])} exceeded OS command-line length limit (WinError 206). "
                "Next: pass large path lists via stdin instead of argv."
            ) from exc
        raise RuntimeError("git executable not found on PATH. Next: install git.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"git {' '.join(args[:2])} timed out (>20s). Next: narrow --base range."
        ) from exc


def resolve_repo_root(repo: Path) -> Path:
    if not repo.exists() or not repo.is_dir():
        raise RuntimeError(f"repo path does not exist: {repo}. Next: pass --repo <git-root>.")
    chk = run_git(repo, ["rev-parse", "--is-inside-work-tree"])
    if chk.returncode != 0 or chk.stdout.strip() != "true":
        raise RuntimeError(f"not a git repository: {repo.resolve()}. Next: pass --repo <git-root>.")
    top = run_git(repo, ["rev-parse", "--show-toplevel"])
    return Path(top.stdout.strip()) if (top.returncode == 0 and top.stdout.strip()) else repo.resolve()


def norm_repo_path(rel: str) -> str:
    norm = re.sub(r"/+", "/", rel.replace("\\", "/"))
    while norm.startswith("./") or norm.startswith("/"):
        norm = norm[2:] if norm.startswith("./") else norm[1:]
    return norm
