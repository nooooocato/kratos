#!/usr/bin/env python3
"""Kratos Verify Scope: zero-wordlist, self-guiding Git diff scope & verification radar.

Pure Python stdlib (zero external deps, zero hardcoded language/framework wordlists).
Emits mechanical Git facts by default (`FACTS_ONLY`), and prompts the calling LLM with
concrete flags to supply stack-accurate patterns for THIS repo (`literal` by default;
prefix `re:` for regex):
  - `--test-glob <glob>`     Partition changed files into test vs non-test (repeatable)
  - `--interactive <pat>`    Extract added/changed UI/CLI interaction points (repeatable)
  - `--guard <pat>`          Flag forbidden added tokens such as skips/stubs (exit 2)
  - `--assert <pat>`         Check net assertion drops in `--test-glob` files, incl. deleted tests (exit 2)
  - `--locked-from <sha>`    Audit exact blob identity of files locked in a red-test commit (exit 2 on any edit)
  - `--locks-from-plan <p>`  Discover `[red_lock: <sha>]` anchors read-only from `plan.md` (repeatable)
  - `--ignore-glob <glob>`   Exclude generated/lock/trivial paths from scope lists (repeatable)

Exit codes:
  0 = CLEAN (active probes clean), FACTS_ONLY (no --guard or --assert+--test-glob ran), or --no-fail
  2 = ATTENTION (caller-supplied --guard hit or --assert net drop; NOT a script crash)
  1 = ERROR (invalid args, invalid/empty pattern, missing git/repo, or unreachable --base/--head)
"""

from __future__ import annotations

import argparse
from collections import Counter
import fnmatch
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import NamedTuple

from locked_tests import audit_locked_commits, get_hidden_index_flags
from protocol_gates import (
    PROTOCOL_REL,
    detect_protocol_gate_upgrades,
    diff_protocol_gates,
    format_protocol_gates_line,
    parse_protocol_gates,
    read_protocol_worktree,
)

EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
COMMENT_LINE_RE = re.compile(r"^\s*(?://|--|/\*|\*(?:\s|$)|<!--|#(?!\[))")
_INLINE_OR_COMMENT_RE = re.compile(r"(`+)[^\n`]*?\1|<!--.*?-->", re.DOTALL)
PLAN_RED_LOCK_RE = re.compile(r"\[red_lock\s*:\s*([^\]\n]*)\]", re.IGNORECASE)
HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
DIFF_BASE_ARGS = [
    "diff",
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--no-relative",
    "--no-renames",
    "--inter-hunk-context=0",
    "--src-prefix=a/",
    "--dst-prefix=b/",
]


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


class KratosArgParser(argparse.ArgumentParser):
    """Ensure CLI usage errors exit 1, never colliding with ATTENTION exit 2."""

    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        print(
            f"[verify_scope] invalid arguments: {message}\n"
            "Next: run with --help for valid flags and a 1-line example.",
            file=sys.stderr,
        )
        raise SystemExit(1)


class Matcher:
    """Matches either a literal substring (default, shell-safe) or regex (`re:<pattern>`)."""

    def __init__(self, raw: str, flag_name: str, *, forbid_empty_match: bool = False) -> None:
        self.raw = raw
        if not raw:
            raise RuntimeError(
                f"empty pattern in {flag_name}. "
                "Next: pass a non-empty literal substring or 're:<regex>'."
            )
        if raw.startswith("re:"):
            expr = raw[3:]
            if not expr:
                raise RuntimeError(
                    f"empty regex in {flag_name} '{raw}'. "
                    "Next: provide a non-empty regex after 're:'."
                )
            try:
                rx = re.compile(expr)
            except re.error as exc:
                raise RuntimeError(
                    f"invalid regex in {flag_name} '{raw}': {exc}. "
                    "Next: fix regex syntax after 're:' or omit 're:' for literal substring match."
                ) from exc
            if forbid_empty_match and rx.search("") is not None:
                raise RuntimeError(
                    f"zero-width regex in {flag_name} '{raw}' matches empty string. "
                    "Next: require at least one character in the assertion pattern."
                )
            self._rx: re.Pattern[str] | None = rx
            self.expr = expr
            self.lit = ""
        else:
            self._rx = None
            self.expr = ""
            self.lit = raw

    @property
    def is_regex(self) -> bool:
        return self._rx is not None

    def matches(self, line: str) -> bool:
        if self._rx is not None:
            return bool(self._rx.search(line))
        return self.lit in line

    def find_spans(self, line: str) -> list[tuple[int, int]]:
        if self._rx is not None:
            return [(m.start(), m.end()) for m in self._rx.finditer(line)]
        spans: list[tuple[int, int]] = []
        step = len(self.lit)
        pos = 0
        while True:
            idx = line.find(self.lit, pos)
            if idx == -1:
                break
            spans.append((idx, idx + step))
            pos = idx + step
        return spans


def _strip_comments_from_line(line: str) -> str:
    """Strip inline/trailing comments (`//`, `/*...*/`, `<!--...-->`, `--`, `#`) outside string literals."""
    if COMMENT_LINE_RE.match(line):
        return ""
    out: list[str] = []
    i = 0
    n = len(line)
    in_quote: str | None = None
    while i < n:
        ch = line[i]
        if in_quote is not None:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(line[i + 1])
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch == '"':
            in_quote = '"'
            out.append(ch)
            i += 1
            continue
        if ch == "'":
            # Only treat `'` as a string delimiter when a matching unescaped `'` closes on this line
            # (prevents Rust lifetimes like `'a` from swallowing trailing comments).
            j = i + 1
            found_close = False
            while j < n:
                if line[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if line[j] == "'":
                    found_close = True
                    break
                j += 1
            if found_close:
                in_quote = "'"
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and line[i + 1] == "/":
            break
        if ch == "/" and i + 1 < n and line[i + 1] == "*":
            end = line.find("*/", i + 2)
            if end == -1:
                break
            out.append(" ")
            i = end + 2
            continue
        if ch == "<" and line[i : i + 4] == "<!--":
            end = line.find("-->", i + 4)
            if end == -1:
                break
            out.append(" ")
            i = end + 3
            continue
        if ch == "-" and i + 1 < n and line[i + 1] == "-" and (i == 0 or line[i - 1].isspace()):
            # SQL / Lua / Haskell trailing `--` comment (avoids decrement `i--`)
            if i + 2 == n or line[i + 2].isspace() or line[i + 2] == "-":
                break
        if ch == "#":
            nxt = line[i + 1] if i + 1 < n else ""
            prv = line[i - 1] if i > 0 else ""
            # Preserve Rust attrs `#[` / `#![`, raw strings `r#"`, JS private fields `.#`, entities `&#`
            if nxt not in ("[", "!", '"', "#") and prv not in (".", "&", "$"):
                break
        out.append(ch)
        i += 1
    return "".join(out)


def count_assertions(lines: list[str], matchers: list[Matcher]) -> int:
    """Count non-overlapping assertion matches per line across independent matchers (skips comments)."""
    total = 0
    for ln in lines:
        code = _strip_comments_from_line(ln)
        if not code.strip():
            continue
        spans: list[tuple[int, int]] = []
        for m in matchers:
            spans.extend(m.find_spans(code))
        if not spans:
            continue
        spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
        cur_end = -1
        for start, end in spans:
            if start >= cur_end:
                total += 1
                cur_end = end
    return total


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


def count_lines_from_commit(repo: Path, head_sha: str, rels: list[str]) -> dict[str, int]:
    """Batch-count lines of tracked blobs at `head_sha` via a single `git cat-file --batch` call."""
    if not rels:
        return {}
    payload = "".join(f"{head_sha}:{rel}\n" for rel in rels).encode("utf-8")
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", "-C", str(repo), "cat-file", "--batch"],
            input=payload,
            capture_output=True,
            env=_clean_git_env(),
            timeout=20,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return {rel: 0 for rel in rels}
    if proc.returncode != 0:
        return {rel: 0 for rel in rels}

    data = proc.stdout
    pos = 0
    counts: dict[str, int] = {}
    for rel in rels:
        nl = data.find(b"\n", pos)
        if nl == -1:
            counts[rel] = 0
            continue
        hdr = data[pos:nl]
        pos = nl + 1
        if hdr.endswith(b" missing") or hdr.endswith(b" ambiguous"):
            counts[rel] = 0
            continue
        parts = hdr.split(b" ")
        if len(parts) < 3:
            counts[rel] = 0
            continue
        obj_type = parts[1]
        try:
            size = int(parts[2])
        except ValueError:
            counts[rel] = 0
            continue
        body = data[pos : pos + size]
        pos += size + 1  # trailing LF appended by git cat-file --batch
        if obj_type == b"blob":
            counts[rel] = body.count(b"\n") + (0 if (not body or body.endswith(b"\n")) else 1)
        else:
            counts[rel] = 0
    return counts


def resolve_refs(repo: Path, base: str, head: str, worktree: bool) -> tuple[Path, str, str]:
    """Normalize repo to git toplevel and resolve full 40-char SHAs (or 'WORKTREE' for head)."""
    if not repo.exists() or not repo.is_dir():
        raise RuntimeError(f"repo path does not exist: {repo}. Next: pass --repo <git-root>.")
    chk = run_git(repo, ["rev-parse", "--is-inside-work-tree"])
    if chk.returncode != 0 or chk.stdout.strip() != "true":
        raise RuntimeError(f"not a git repository: {repo.resolve()}. Next: pass --repo <git-root>.")
    top = run_git(repo, ["rev-parse", "--show-toplevel"])
    repo_root = Path(top.stdout.strip()) if (top.returncode == 0 and top.stdout.strip()) else repo.resolve()

    if worktree:
        if base:
            raise RuntimeError(
                "cannot combine --worktree with --base. "
                "Next: omit --base to diff HEAD against working tree, or omit --worktree for commit range."
            )
        if head != "HEAD":
            raise RuntimeError(
                "cannot combine --worktree with --head. "
                "Next: omit --head in --worktree mode, or omit --worktree for historical --head."
            )
        h = run_git(repo_root, ["rev-parse", "--verify", "HEAD^{commit}"])
        if h.returncode != 0:
            raise RuntimeError("HEAD is unborn. Next: make an initial commit first.")
        return repo_root, h.stdout.strip(), "WORKTREE"

    h = run_git(repo_root, ["rev-parse", "--verify", f"{head}^{{commit}}"])
    if h.returncode != 0:
        raise RuntimeError(f"invalid --head '{head}'. Next: verify with `git rev-parse --verify <rev>`.")
    head_sha = h.stdout.strip()

    if base:
        if base == EMPTY_TREE_SHA:
            base_sha = EMPTY_TREE_SHA
        else:
            b = run_git(repo_root, ["rev-parse", "--verify", f"{base}^{{commit}}"])
            if b.returncode != 0:
                raise RuntimeError(
                    f"invalid or unreachable --base '{base}'. "
                    "Next: pass a valid commit SHA (e.g. --base HEAD~1 or track base SHA)."
                )
            base_sha = b.stdout.strip()
            if base_sha != head_sha:
                rev_chk = run_git(repo_root, ["merge-base", "--is-ancestor", head_sha, base_sha])
                if rev_chk.returncode == 0:
                    raise RuntimeError(
                        f"--base '{base}' ({base_sha[:12]}) is a descendant of --head ({head_sha[:12]}). "
                        "Next: swap --base and --head so --base precedes --head."
                    )
    else:
        parent = run_git(repo_root, ["rev-parse", "--verify", f"{head_sha}~1^{{commit}}"])
        base_sha = parent.stdout.strip() if parent.returncode == 0 else EMPTY_TREE_SHA

    return repo_root, base_sha, head_sha


def _expand_double_star(ng: str) -> list[str]:
    if "**/" not in ng:
        return [ng]
    variants = [ng]
    while any("**/" in v for v in variants):
        nxt: list[str] = []
        for v in variants:
            if "**/" in v:
                nxt.append(v.replace("**/", "", 1))
                nxt.append(v.replace("**/", "*/", 1))
            else:
                nxt.append(v)
        variants = list(dict.fromkeys(nxt))[:16]
    return variants


def matches_any_glob(path: str, globs: list[str]) -> bool:
    norm = path.replace("\\", "/")
    name = Path(norm).name
    for g in globs:
        ng = g.replace("\\", "/")
        for v in _expand_double_star(ng):
            if "/" in v:
                if fnmatch.fnmatchcase(norm, v):
                    return True
            else:
                if fnmatch.fnmatchcase(norm, v) or fnmatch.fnmatchcase(name, v):
                    return True
    return False


def _is_plain_text_blob(repo: Path, sha: str, rel: str, *, worktree: bool = False) -> bool:
    """Return True iff the file content exists and has no NUL byte in its first 8192 bytes."""
    sample: bytes | None = None
    if worktree:
        fp = repo / rel
        if fp.is_file():
            try:
                sample = fp.read_bytes()[:8192]
            except OSError:
                return False
    else:
        if sha == EMPTY_TREE_SHA:
            return False
        try:
            bp = subprocess.run(
                ["git", "-c", "core.quotepath=false", "-C", str(repo), "show", f"{sha}:{rel}"],
                capture_output=True,
                env=_clean_git_env(),
                timeout=15,
                check=False,
            )
            if bp.returncode == 0:
                sample = bp.stdout[:8192]
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return False
    return sample is not None and b"\x00" not in sample


def _strip_fences_and_comments(text: str) -> str:
    """Strip CommonMark fenced code blocks and bare HTML comments while keeping inline code spans."""
    out: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip(" \t")
        if fence_char is None:
            m = re.match(r"^(`{3,})(?!.*`)|^(~{3,})", stripped)
            if m:
                tok = m.group(1) or m.group(2)
                fence_char = tok[0]
                fence_len = len(tok)
                continue
            out.append(line)
        else:
            if re.match(rf"^{re.escape(fence_char)}{{{fence_len},}}[ \t]*\r?\n?$", stripped):
                fence_char = None
                fence_len = 0
    joined = "".join(out)
    return _INLINE_OR_COMMENT_RE.sub(lambda m: m.group(0) if m.group(1) else "", joined)


def parse_plan_red_locks(text: str) -> tuple[list[str], list[str]]:
    """Extract `(valid_hex_shas, malformed_tokens)` from `[red_lock: ...]` anchors in plan Markdown."""
    cleaned = _strip_fences_and_comments(text)
    valid: list[str] = []
    seen: set[str] = set()
    malformed: list[str] = []
    for m in PLAN_RED_LOCK_RE.finditer(cleaned):
        raw_val = m.group(1).strip()
        if raw_val.startswith("<") and raw_val.endswith(">"):
            continue  # Template placeholder like `<7-char-sha>`
        if HEX_SHA_RE.match(raw_val):
            low = raw_val.lower()
            if low not in seen:
                seen.add(low)
                valid.append(low)
        else:
            malformed.append(m.group(0))
    return valid, malformed


def _scan_plan_history_locks(
    repo: Path,
    base_sha: str,
    target_rev: str,
    git_path: str,
    exclude_commit: str | None = None,
) -> tuple[list[str], bool]:
    """Scan `--follow` commit history of `git_path` across base..target (catches renames & mid-track delete)."""
    log_range = target_rev if base_sha == EMPTY_TREE_SHA else f"{base_sha}..{target_rev}"
    # Try `--follow` (follows renames/moves); also include case-insensitive pathspec fallback on Windows.
    hist_proc = run_git(
        repo,
        ["log", "--follow", "-M10%", "--name-only", "--format=%x1e%H", log_range, "--", git_path],
    )
    entries: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    if hist_proc.returncode == 0:
        for block in hist_proc.stdout.split("\x1e"):
            lines = [ln.strip() for ln in split_lf_lines(block) if ln.strip()]
            if len(lines) < 2:
                continue
            csha = lines[0]
            hpath = lines[1].replace("\\", "/")
            if (csha, hpath) not in seen_pairs:
                seen_pairs.add((csha, hpath))
                entries.append((csha, hpath))

    # Case-only rename fallback (git `--follow` misses case-only renames when pathspec is case-sensitive)
    icase_proc = run_git(
        repo,
        ["log", "--name-only", "--format=%x1e%H", log_range, "--", f":(icase){git_path}"],
    )
    if icase_proc.returncode == 0:
        for block in icase_proc.stdout.split("\x1e"):
            lines = [ln.strip() for ln in split_lf_lines(block) if ln.strip()]
            if len(lines) < 2:
                continue
            csha = lines[0]
            hpath = lines[1].replace("\\", "/")
            if (csha, hpath) not in seen_pairs:
                seen_pairs.add((csha, hpath))
                entries.append((csha, hpath))

    found_shas: list[str] = []
    for csha, hpath in entries:
        if exclude_commit and csha == exclude_commit:
            continue
        ctext, _ = _git_show_case_tolerant(repo, csha, hpath)
        if ctext is None:
            continue
        cshas, _ = parse_plan_red_locks(ctext)
        for c_lock in cshas:
            if not _sha_present_in(c_lock, found_shas):
                found_shas.append(c_lock)
    return found_shas, bool(entries)


def _sha_present_in(target: str, pool: list[str]) -> bool:
    t = target.lower()
    return any(p.startswith(t) or t.startswith(p) for p in pool)


def _git_show_case_tolerant(repo: Path, rev: str, rel_posix: str) -> tuple[str | None, str]:
    """Read `rev:rel_posix`, falling back to case-insensitive tree match (e.g. Windows plan.md -> PLAN.md)."""
    p = run_git(repo, ["show", f"{rev}:{rel_posix}"])
    if p.returncode == 0:
        return p.stdout, rel_posix
    ls = run_git(repo, ["ls-tree", "-r", "--name-only", rev])
    if ls.returncode == 0:
        target_low = rel_posix.lower()
        for entry in split_lf_lines(ls.stdout):
            norm = entry.replace("\\", "/")
            if norm.lower() == target_low:
                p2 = run_git(repo, ["show", f"{rev}:{norm}"])
                if p2.returncode == 0:
                    return p2.stdout, norm
    return None, rel_posix


def _resolve_plan_locks(
    repo: Path,
    base_sha: str,
    head_sha: str,
    worktree: bool,
    plan_paths: list[str],
) -> tuple[list[str], list[str], list[dict]]:
    """Read `[red_lock: <sha>]` from plan files and flag malformed or removed lock anchors."""
    import os as _os

    repo_res = repo.resolve()
    plan_labels: list[str] = []
    discovered: list[str] = []
    flags: list[dict] = []

    for raw_p in plan_paths:
        if not raw_p.strip():
            raise RuntimeError(
                "empty path in --locks-from-plan. Next: pass a path to plan.md."
            )
        p = Path(raw_p)
        if p.is_absolute():
            abs_p = p.resolve()
            in_repo = abs_p.is_relative_to(repo_res)
            rel_posix = abs_p.relative_to(repo_res).as_posix() if in_repo else str(abs_p)
        else:
            norm_rel = Path(_os.path.normpath(raw_p)).as_posix()
            while norm_rel.startswith("./"):
                norm_rel = norm_rel[2:]
            abs_p = (repo_res / norm_rel).resolve()
            in_repo = abs_p.is_relative_to(repo_res)
            rel_posix = norm_rel if in_repo else str(abs_p)
        plan_labels.append(rel_posix)

        base_text: str | None = None
        base_rel = rel_posix
        if in_repo and base_sha != EMPTY_TREE_SHA:
            base_text, base_rel = _git_show_case_tolerant(repo, base_sha, rel_posix)

        head_text: str | None = None
        head_rel = rel_posix
        if worktree or not in_repo:
            if abs_p.is_file():
                try:
                    head_text = abs_p.read_text(encoding="utf-8", errors="replace")
                except OSError as exc:
                    raise RuntimeError(f"failed reading --locks-from-plan '{raw_p}': {exc}") from exc
        else:
            head_text, head_rel = _git_show_case_tolerant(repo, head_sha, rel_posix)

        target_rev = "HEAD" if worktree else head_sha
        hist_shas: list[str] = []
        existed_in_history = False
        if in_repo:
            git_path = head_rel if head_text is not None else base_rel
            hist_shas, existed_in_history = _scan_plan_history_locks(
                repo,
                base_sha,
                target_rev,
                git_path,
                exclude_commit=None if worktree else head_sha,
            )

        if head_text is None:
            if base_text is not None or existed_in_history:
                # Plan file existed at base_sha or in mid-track history and was deleted: audit removed locks!
                head_text = ""
            else:
                raise RuntimeError(
                    f"plan file not found for --locks-from-plan '{raw_p}'. "
                    "Next: pass a valid repo-relative or absolute path to plan.md."
                )

        head_shas, malformed = parse_plan_red_locks(head_text)
        for bad in malformed:
            flags.append(
                {
                    "type": "MALFORMED_LOCK_ANCHOR",
                    "file": rel_posix,
                    "line": None,
                    "detail": f"`{rel_posix}` contains malformed red-lock anchor `{bad}` (expected 7–40 hex SHA)",
                }
            )
        for sha in head_shas:
            if not _sha_present_in(sha, discovered):
                discovered.append(sha)

        historical_shas: list[str] = []
        if base_text is not None:
            base_shas, _ = parse_plan_red_locks(base_text)
            for b_sha in base_shas:
                if not _sha_present_in(b_sha, historical_shas):
                    historical_shas.append(b_sha)
        for c_lock in hist_shas:
            if not _sha_present_in(c_lock, historical_shas):
                historical_shas.append(c_lock)

        if historical_shas:
            for b_sha in historical_shas:
                if not _sha_present_in(b_sha, head_shas):
                    flags.append(
                        {
                            "type": "LOCK_ANCHOR_REMOVED",
                            "file": rel_posix,
                            "line": None,
                            "detail": (
                                f"`{rel_posix}` removed `[red_lock: {b_sha}]` since `{base_sha[:12]}`; "
                                "verify `[TEST_DISPUTE]` or rollback before Pass"
                            ),
                        }
                    )
                    anc = run_git(repo, ["merge-base", "--is-ancestor", b_sha, target_rev])
                    if anc.returncode == 0 and not _sha_present_in(b_sha, discovered):
                        discovered.append(b_sha)

    return plan_labels, discovered, flags


def analyze(
    repo: Path,
    base_sha: str,
    head_sha: str,
    worktree: bool,
    test_globs: list[str],
    ignore_globs: list[str],
    interactive_matchers: list[Matcher],
    guard_matchers: list[Matcher],
    assert_matchers: list[Matcher],
    locked_from_refs: list[str],
    max_lines: int,
    no_hints: bool,
    no_fail: bool,
    locks_from_plan: list[str] | None = None,
    *,
    ignore_inflight_markers: set[str] | None = None,
    ignore_work_untracked: bool = False,
) -> dict:
    diff_range = [base_sha] if worktree else [f"{base_sha}..{head_sha}"]

    ns_proc = run_git(repo, [*DIFF_BASE_ARGS, "--name-status", *diff_range])
    if ns_proc.returncode != 0:
        raise RuntimeError(f"git diff --name-status failed: {ns_proc.stderr.strip()}")
    status_by_file: dict[str, str] = {}
    ignored_count = 0
    for ln in split_lf_lines(ns_proc.stdout):
        cols = ln.split("\t", 1)
        if len(cols) == 2:
            rel = cols[1].replace("\\", "/")
            if matches_any_glob(rel, ignore_globs):
                ignored_count += 1
            else:
                status_by_file[rel] = cols[0].strip()

    num_proc = run_git(repo, [*DIFF_BASE_ARGS, "--numstat", *diff_range])
    if num_proc.returncode != 0:
        raise RuntimeError(f"git diff --numstat failed: {num_proc.stderr.strip()}")
    numstat: dict[str, tuple[int, int, bool]] = {}
    for ln in split_lf_lines(num_proc.stdout):
        cols = ln.split("\t", 2)
        if len(cols) == 3:
            add_s, del_s, rel = cols[0], cols[1], cols[2].replace("\\", "/")
            if rel in status_by_file:
                is_bin = add_s == "-" and del_s == "-"
                numstat[rel] = (
                    0 if is_bin else int(add_s),
                    0 if is_bin else int(del_s),
                    is_bin,
                )

    udiff_proc = run_git(repo, [*DIFF_BASE_ARGS, "-U0", *diff_range])
    if udiff_proc.returncode != 0:
        raise RuntimeError(f"git diff failed: {udiff_proc.stderr.strip()}")

    cur_file = ""
    old_file = ""
    new_line = 0
    rem_old = 0
    rem_new = 0
    added_by_file: dict[str, list[tuple[int, str]]] = {}
    removed_by_file: dict[str, list[str]] = {}

    for raw in split_lf_lines(udiff_proc.stdout):
        # Strictly track hunk line counts so code lines like `++ b/fake` cannot hijack headers.
        if rem_old > 0 or rem_new > 0:
            if raw.startswith("+"):
                if cur_file:
                    added_by_file.setdefault(cur_file, []).append((new_line, raw[1:]))
                new_line += 1
                rem_new = max(0, rem_new - 1)
            elif raw.startswith("-"):
                if cur_file:
                    removed_by_file.setdefault(cur_file, []).append(raw[1:])
                rem_old = max(0, rem_old - 1)
            elif raw.startswith(" ") or raw == "":
                new_line += 1
                rem_old = max(0, rem_old - 1)
                rem_new = max(0, rem_new - 1)
            elif raw.startswith("\\"):
                pass  # "\ No newline at end of file" does not consume hunk counts
            continue

        if raw.startswith("diff --git "):
            cur_file = ""
            old_file = ""
            continue
        if raw.startswith("--- a/"):
            cand = raw[6:].replace("\\", "/")
            old_file = cand if cand in status_by_file else cand.rstrip("\t")
            continue
        if raw.startswith("--- /dev/null"):
            old_file = ""
            continue
        if raw.startswith("+++ b/"):
            cand = raw[6:].replace("\\", "/")
            rel = cand if cand in status_by_file else cand.rstrip("\t")
            cur_file = rel if rel in status_by_file else ""
            if cur_file:
                added_by_file.setdefault(cur_file, [])
                removed_by_file.setdefault(cur_file, [])
            continue
        if raw.startswith("+++ /dev/null"):
            # Keep deleted files active so removed assertions in deleted test files are audited
            cur_file = old_file if old_file in status_by_file else ""
            if cur_file:
                removed_by_file.setdefault(cur_file, [])
            continue
        m = HUNK_RE.match(raw)
        if m:
            rem_old = int(m.group(2)) if m.group(2) is not None else 1
            new_line = int(m.group(3))
            rem_new = int(m.group(4)) if m.group(4) is not None else 1
            continue

    # In --worktree mode, also include untracked non-ignored files so new files cannot evade probes.
    if worktree:
        ls_proc = run_git(repo, ["ls-files", "--others", "--exclude-standard"])
        if ls_proc.returncode == 0:
            for ln in split_lf_lines(ls_proc.stdout):
                rel = ln.replace("\\", "/")
                if not rel or rel in status_by_file:
                    continue
                if matches_any_glob(rel, ignore_globs):
                    ignored_count += 1
                    continue
                fp = repo / rel
                if not fp.is_file():
                    continue
                status_by_file[rel] = "?"
                try:
                    raw_bytes = fp.read_bytes()
                except OSError:
                    numstat[rel] = (0, 0, True)
                    continue
                if b"\x00" in raw_bytes[:8192]:
                    numstat[rel] = (0, 0, True)
                    continue
                file_lines = split_lf_lines(raw_bytes.decode("utf-8", errors="replace"))
                numstat[rel] = (len(file_lines), 0, False)
                added_by_file[rel] = [(idx, txt) for idx, txt in enumerate(file_lines, 1)]
                removed_by_file[rel] = []

    line_counts: dict[str, int] = {}
    if worktree:
        for rel, st in status_by_file.items():
            _, _, is_bin = numstat.get(rel, (0, 0, False))
            if st != "D" and not is_bin:
                fp = repo / rel
                if fp.is_file():
                    try:
                        line_counts[rel] = len(
                            split_lf_lines(fp.read_bytes().decode("utf-8", errors="replace"))
                        )
                    except OSError:
                        line_counts[rel] = 0
    else:
        to_count = [
            rel
            for rel, st in sorted(status_by_file.items())
            if st != "D" and not numstat.get(rel, (0, 0, False))[2]
        ]
        line_counts = count_lines_from_commit(repo, head_sha, to_count)

    ext_counts: Counter[str] = Counter()
    all_files: list[dict] = []
    test_files: list[str] = []
    non_test_files: list[str] = []
    deleted_files: list[str] = []
    oversized_files: list[dict] = []

    for rel, st in sorted(status_by_file.items()):
        ext = Path(rel).suffix.lower() or "(no-ext)"
        ext_counts[ext] += 1
        added_n, del_n, is_bin = numstat.get(rel, (0, 0, False))
        is_test = bool(test_globs) and matches_any_glob(rel, test_globs)
        if st == "D":
            deleted_files.append(rel)
        if is_test:
            test_files.append(rel)
        elif st != "D":
            non_test_files.append(rel)

        cur_lines = line_counts.get(rel, 0) if (st != "D" and not is_bin) else 0
        if max_lines > 0 and cur_lines > max_lines:
            oversized_files.append({"file": rel, "lines": cur_lines})

        all_files.append(
            {
                "file": rel,
                "status": st,
                "added": added_n,
                "deleted": del_n,
                "lines": cur_lines,
                "is_test": is_test,
            }
        )

    interactive_hits: list[dict] = []
    red_flags: list[dict] = []

    if interactive_matchers:
        for rel in non_test_files:
            for lno, txt in added_by_file.get(rel, []):
                if any(m.matches(txt) for m in interactive_matchers):
                    interactive_hits.append(
                        {"file": rel, "line": lno, "snippet": txt.strip()[:100]}
                    )

    if guard_matchers:
        for rel in sorted(status_by_file):
            for lno, txt in added_by_file.get(rel, []):
                hit = next((m for m in guard_matchers if m.matches(txt)), None)
                if hit is not None:
                    red_flags.append(
                        {
                            "type": "GUARD_HIT",
                            "file": rel,
                            "line": lno,
                            "pattern": hit.raw,
                            "detail": f"`{rel}:{lno}` matched `{hit.raw}`: {txt.strip()[:90]}",
                        }
                    )

    flagged_binary_tests: set[str] = set()
    audited_text_test_files = 0
    total_assert_added = 0
    total_assert_removed = 0
    if assert_matchers and test_files:
        for tf in test_files:
            if numstat.get(tf, (0, 0, False))[2]:
                st = status_by_file.get(tf, "")
                head_is_text = st != "D" and _is_plain_text_blob(repo, head_sha, tf, worktree=worktree)
                base_is_text = st not in ("A", "?") and _is_plain_text_blob(repo, base_sha, tf)
                if head_is_text or base_is_text:
                    flagged_binary_tests.add(tf)
                    red_flags.append(
                        {
                            "type": "BINARY_TEST_FILE",
                            "file": tf,
                            "line": None,
                            "detail": f"`{tf}` matched `--test-glob` but git emitted a binary/no-diff patch (check `.gitattributes`)",
                        }
                    )
                continue
            added_lines = [txt for _, txt in added_by_file.get(tf, [])]
            removed_lines = removed_by_file.get(tf, [])
            if any(_strip_comments_from_line(ln).strip() for ln in added_lines) or any(
                _strip_comments_from_line(ln).strip() for ln in removed_lines
            ):
                audited_text_test_files += 1
            add_a = count_assertions(added_lines, assert_matchers)
            rem_a = count_assertions(removed_lines, assert_matchers)
            total_assert_added += add_a
            total_assert_removed += rem_a
            if rem_a > add_a:
                red_flags.append(
                    {
                        "type": "ASSERTION_DROP",
                        "file": tf,
                        "line": None,
                        "detail": f"`{tf}` net assertion drop (-{rem_a} / +{add_a})",
                    }
                )

    if guard_matchers or interactive_matchers:
        for rel, st in sorted(status_by_file.items()):
            if st == "D" or rel in flagged_binary_tests or not numstat.get(rel, (0, 0, False))[2]:
                continue
            if _is_plain_text_blob(repo, head_sha, rel, worktree=worktree):
                red_flags.append(
                    {
                        "type": "MASKED_TEXT_FILE",
                        "file": rel,
                        "line": None,
                        "detail": f"`{rel}` is plain text but git emitted a binary/no-diff patch (check `.gitattributes`)",
                    }
                )

    hints: list[str] = []
    if not no_hints and status_by_file:
        missing = []
        if not test_globs:
            missing.append("--test-glob <glob>")
        if not interactive_matchers:
            missing.append("--interactive <pat>")
        if not guard_matchers:
            missing.append("--guard <pat>")
        if not assert_matchers:
            missing.append("--assert <pat>")
        if assert_matchers and not test_globs:
            hints.append(
                "`--assert` needs `--test-glob <glob>` to know which changed files are tests."
            )
        elif assert_matchers and test_globs and not test_files:
            hints.append(
                "`--test-glob` matched 0 changed files; `--assert` did not audit any file (check glob casing/paths)."
            )
        elif missing:
            ext_summary = ", ".join(f"{k}({v})" for k, v in ext_counts.most_common(6))
            hints.append(
                f"Detected extensions: {ext_summary}. Zero hardcoded wordlists — re-run by repeating flags as needed: "
                f"{' / '.join(missing)} "
                "(scope: --interactive=non-test `+` lines, --guard=all `+` lines, --assert=`-`/`+` in --test-glob; "
                "literal by default, `re:` for regex; case-sensitive glob supporting `**/`; `--no-hints` for pure-facts)."
            )
    elif not no_hints and ignored_count > 0 and not status_by_file:
        hints.append(
            f"All {ignored_count} changed file(s) were excluded by `--ignore-glob`; 0 files audited (NOT CLEAN)."
        )

    oversized_files.sort(key=lambda x: -x["lines"])

    ignored_markers = ignore_inflight_markers or set()
    auditing_live = worktree
    if not worktree:
        cur_head = run_git(repo, ["rev-parse", "--verify", "HEAD"])
        if cur_head.returncode == 0 and cur_head.stdout.strip() == head_sha:
            auditing_live = True
            filter_work = bool(ignore_work_untracked or ignored_markers)
            st_args = ["status", "--porcelain", "-uall" if filter_work else "-unormal"]
            wt_st = run_git(repo, st_args)
            dirty_lines = []
            for ln in split_lf_lines(wt_st.stdout):
                if not ln.strip():
                    continue
                if filter_work and ln[:2] == "??":
                    p = ln[3:].strip().strip('"').replace("\\", "/")
                    if ignore_work_untracked and (p == ".work" or p.startswith(".work/")):
                        continue
                    if ignored_markers and p.startswith(".work/integrator/"):
                        continue
                dirty_lines.append(ln)
            if dirty_lines:
                red_flags.append(
                    {
                        "type": "DIRTY_WORKTREE",
                        "file": "(worktree)",
                        "line": None,
                        "detail": (
                            f"working tree has {len(dirty_lines)} uncommitted change(s) while auditing `HEAD` "
                            f"(e.g. `{dirty_lines[0].strip()[:80]}`); commit/stash before running L0-L3 or pass `--worktree`"
                        ),
                    }
                )

    if auditing_live:
        for flag_label, rel in get_hidden_index_flags(repo, run_git):
            red_flags.append(
                {
                    "type": "HIDDEN_INDEX_FLAG",
                    "file": rel,
                    "line": None,
                    "detail": (
                        f"`{rel}` carries git index flag `{flag_label}` (hides on-disk edits from `git status`); "
                        f"clear with `git update-index --no-{flag_label} -- {rel}` before Pass"
                    ),
                }
            )

    head_detached = False
    if not auditing_live:
        sym_chk = run_git(repo, ["symbolic-ref", "-q", "HEAD"])
        head_detached = sym_chk.returncode != 0

    for marker_name, marker_label in (
        ("red-inflight.json", "RED_WAVE"),
        ("wave-inflight.json", "WAVE"),
        ("preflight-inflight.json", "preflight"),
    ):
        if marker_name in ignored_markers:
            continue
        inflight_marker = repo / ".work" / "integrator" / marker_name
        if inflight_marker.is_file():
            inf_pre = ""
            inf_branch_ref = ""
            corrupt = False
            try:
                parsed_inf = json.loads(inflight_marker.read_text(encoding="utf-8"))
                if isinstance(parsed_inf, dict):
                    inf_pre = str(parsed_inf.get("pre_wave", "")).strip()
                    inf_branch_ref = str(parsed_inf.get("orig_branch_ref", "")).strip()
                    if not inf_branch_ref:
                        ob = str(parsed_inf.get("orig_branch", "")).strip()
                        if ob:
                            inf_branch_ref = f"refs/heads/{ob}"
                else:
                    corrupt = True
            except (OSError, json.JSONDecodeError):
                corrupt = True
            branch_matches_head = False
            if inf_branch_ref and not auditing_live:
                br_rev = run_git(repo, ["rev-parse", "--verify", f"{inf_branch_ref}^{{commit}}"])
                branch_matches_head = br_rev.returncode == 0 and br_rev.stdout.strip() == head_sha
            if (
                auditing_live
                or (inf_pre and (head_sha == inf_pre or base_sha == inf_pre))
                or branch_matches_head
                or (corrupt and head_detached)
            ):
                hint_sha = inf_pre or "<PRE_WAVE>"
                red_flags.append(
                    {
                        "type": "INFLIGHT_WAVE_LEFTOVER",
                        "file": f".work/integrator/{marker_name}",
                        "line": None,
                        "detail": (
                            f"interrupted `{marker_label}` sentinel `.work/integrator/{marker_name}` found; "
                            f"run `kratos_ctl.py rollback-wave --pre-wave {hint_sha}` to restore branch & clean worktree before Pass"
                        ),
                    }
                )

    base_proto: str | None = None
    if base_sha != EMPTY_TREE_SHA:
        bp = run_git(repo, ["show", f"{base_sha}:{PROTOCOL_REL}"])
        if bp.returncode == 0:
            base_proto = bp.stdout
    head_proto: str | None = None
    if worktree:
        head_proto = read_protocol_worktree(repo)
    else:
        hp = run_git(repo, ["show", f"{head_sha}:{PROTOCOL_REL}"])
        if hp.returncode == 0:
            head_proto = hp.stdout
    base_gates = parse_protocol_gates(base_proto) if base_proto is not None else None
    head_gates = parse_protocol_gates(head_proto) if head_proto is not None else None
    red_flags.extend(diff_protocol_gates(base_gates, head_gates))
    gate_upgrades = detect_protocol_gate_upgrades(base_gates, head_gates)

    plan_labels, plan_lock_shas, plan_lock_flags = _resolve_plan_locks(
        repo=repo,
        base_sha=base_sha,
        head_sha=head_sha,
        worktree=worktree,
        plan_paths=locks_from_plan or [],
    )
    red_flags.extend(plan_lock_flags)

    merged_lock_refs: list[str] = []
    for ref in [*locked_from_refs, *plan_lock_shas]:
        if ref and ref not in merged_lock_refs:
            merged_lock_refs.append(ref)

    locked_short, locked_checks, locked_flags, total_locked_files = audit_locked_commits(
        repo=repo,
        locked_refs=merged_lock_refs,
        head_sha=head_sha,
        worktree=worktree,
        run_git=run_git,
        check_live_disk=(auditing_live and not worktree),
    )
    red_flags.extend(locked_flags)

    has_scanned = bool(status_by_file)
    assert_probe_unsatisfied = bool(assert_matchers) and audited_text_test_files == 0
    active_audit_probes = not assert_probe_unsatisfied and (
        (bool(guard_matchers) and has_scanned) or (bool(assert_matchers) and audited_text_test_files > 0)
    )
    if assert_probe_unsatisfied and test_files and not no_hints:
        hints.append(
            "`--test-glob` only matched binary, blank/comment-only, or zero-line-diff file(s); `--assert` audited 0 text test lines (NOT CLEAN)."
        )
    elif (
        assert_matchers
        and audited_text_test_files > 0
        and total_assert_added == 0
        and total_assert_removed == 0
        and not no_hints
    ):
        hints.append(
            f"`--assert` matched 0 lines (+0/-0) across {audited_text_test_files} audited test file(s); "
            "check pattern (literal by default; prefix `re:` for regex)."
        )
    if red_flags:
        status = "ATTENTION"
    elif not active_audit_probes:
        status = "FACTS_ONLY"
    else:
        status = "CLEAN"

    return {
        "repo": str(repo.resolve()),
        "base": base_sha[:12],
        "head": "WORKTREE" if worktree else head_sha[:12],
        "status": status,
        "probes": {
            "test_glob": test_globs,
            "ignore_glob": ignore_globs,
            "interactive": [m.raw for m in interactive_matchers],
            "guard": [m.raw for m in guard_matchers],
            "assert": [m.raw for m in assert_matchers],
            "locked_from": locked_short,
            "locks_from_plan": plan_labels,
            "max_lines": max_lines,
            "no_fail": no_fail,
            "worktree": worktree,
        },
        "extensions": dict(ext_counts.most_common()),
        "counts": {
            "total_files": len(status_by_file),
            "non_test": len(non_test_files),
            "tests": len(test_files),
            "deleted": len(deleted_files),
            "ignored": ignored_count,
            "interactive_hits": len(interactive_hits),
            "locked_files": total_locked_files,
            "assertions_added": total_assert_added,
            "assertions_removed": total_assert_removed,
            "protocol_gate_upgrades": len(gate_upgrades),
            "red_flags": len(red_flags),
        },
        "files": all_files,
        "test_files": test_files,
        "non_test_files": non_test_files,
        "deleted_files": deleted_files,
        "interactive_hits": interactive_hits,
        "locked_checks": locked_checks,
        "red_flags": red_flags,
        "oversized_files": oversized_files,
        "protocol_gates": head_gates,
        "protocol_gate_upgrades": gate_upgrades,
        "hints": hints,
    }


def _fmt_probe_list(items: list[str]) -> str:
    return ",".join(items) if items else "(none)"


def render_text(report: dict, top_n: int = 15) -> str:
    c = report["counts"]
    p = report["probes"]
    ext_str = ", ".join(f"{k}({v})" for k, v in list(report["extensions"].items())[:8]) or "none"
    ign_str = f" | {c['ignored']} ignored" if c["ignored"] else ""
    lines = [
        f"# Kratos Verify Scope (`{report['base']}..{report['head']}`)",
        (
            f"- Scope: {c['total_files']} file(s) ({c['non_test']} non-test | {c['tests']} test | "
            f"{c['deleted']} deleted{ign_str}) | extensions: {ext_str}"
        ),
        (
            f"- Probes: test_glob={_fmt_probe_list(p['test_glob'])} | "
            f"interactive={_fmt_probe_list(p['interactive'])} | "
            f"guard={_fmt_probe_list(p['guard'])} | "
            f"assert={_fmt_probe_list(p['assert'])} | "
            f"locked_from={_fmt_probe_list(p.get('locked_from', []))} | "
            f"ignore={_fmt_probe_list(p['ignore_glob'])} | "
            f"no_fail={str(p['no_fail']).lower()}"
        ),
    ]
    up_n = c.get("protocol_gate_upgrades", len(report.get("protocol_gate_upgrades", [])))
    up_suffix = f"; +{up_n} PROTOCOL_GATE_UPGRADED (inspect)" if up_n else ""
    if report["status"] == "ATTENTION":
        if p["no_fail"]:
            lines.append(
                f"- **STATUS: ATTENTION (exit 0 via --no-fail — {c['red_flags']} red flag(s); NOT CLEAN{up_suffix})**"
            )
        else:
            lines.append(
                f"- **STATUS: ATTENTION (exit 2 — {c['red_flags']} red flag(s); NOT a crash, verify before Pass{up_suffix})**"
            )
        for rf in report["red_flags"][:top_n]:
            lines.append(f"  - [{rf['type']}] {rf['detail']}")
        if len(report["red_flags"]) > top_n:
            lines.append(f"  - ... +{len(report['red_flags']) - top_n} more (use `--json`)")
    elif report["status"] == "FACTS_ONLY":
        if p["assert"] and (
            c["tests"] == 0 or any("audited 0 text test lines" in h for h in report["hints"])
        ):
            extra = (
                " (active --guard/locks intact — expected for impl-only wave, otherwise check --test-glob)"
                if (p["guard"] or report.get("locked_checks"))
                else ""
            )
            lines.append(
                f"- **STATUS: FACTS_ONLY (exit 0 — `--assert` audited 0 text test lines; NOT a clean audit{extra}{up_suffix})**"
            )
        else:
            lines.append(
                f"- **STATUS: FACTS_ONLY (exit 0 — no --guard or (--assert + --test-glob) probes active; NOT a clean audit{up_suffix})**"
            )
    else:
        lines.append(
            f"- **STATUS: CLEAN (exit 0 — active probes reported no guard hits or assertion drops{up_suffix})**"
        )

    if report.get("protocol_gate_upgrades"):
        lines.append("- Protocol gate upgrades (non-blocking audit — verify real run & negative self-test for new guards):")
        for up in report["protocol_gate_upgrades"][:top_n]:
            lines.append(f"  - [{up['type']}] {up['detail']}")
        if len(report["protocol_gate_upgrades"]) > top_n:
            lines.append(f"  - ... +{len(report['protocol_gate_upgrades']) - top_n} more (use `--json`)")

    by_rel = {f["file"]: f for f in report["files"]}

    if report["deleted_files"]:
        lines.append(f"- Deleted files ({c['deleted']}):")
        for df in report["deleted_files"][:top_n]:
            lines.append(f"  - `{df}`")

    if report["non_test_files"]:
        label = "Non-test changed files" if report["test_files"] else "Changed files"
        lines.append(f"- {label} ({len(report['non_test_files'])}):")
        for nf in report["non_test_files"][:top_n]:
            meta = by_rel[nf]
            lines.append(f"  - [{meta['status']}] `{nf}` (+{meta['added']}/-{meta['deleted']}, {meta['lines']}L)")
        if len(report["non_test_files"]) > top_n:
            lines.append(f"  - ... +{len(report['non_test_files']) - top_n} more (use `--json`)")

    if report["test_files"]:
        assert_stat = (
            f" | assertions: +{c.get('assertions_added', 0)}/-{c.get('assertions_removed', 0)}"
            if p["assert"]
            else ""
        )
        lines.append(f"- Matched test files ({c['tests']}{assert_stat}):")
        for tf in report["test_files"][:top_n]:
            st = by_rel[tf]["status"]
            tag = f"[{st}] " if st in ("D", "?") else ""
            lines.append(f"  - {tag}`{tf}`")

    if report["interactive_hits"]:
        by_file = len({h["file"] for h in report["interactive_hits"]})
        lines.append(
            f"- Interactive hits ({c['interactive_hits']} across {by_file} file(s) — verify in real E2A run):"
        )
        for h in report["interactive_hits"][:top_n]:
            lines.append(f"  - `{h['file']}:{h['line']}` -> `{h['snippet']}`")
        if len(report["interactive_hits"]) > top_n:
            lines.append(f"  - ... +{len(report['interactive_hits']) - top_n} more (use `--json`)")

    if report["oversized_files"]:
        lines.append("- Oversized changed files:")
        for o in report["oversized_files"][:top_n]:
            lines.append(f"  - `{o['file']}` ({o['lines']}L)")

    if report.get("locked_checks"):
        commits_str = ", ".join(lc["commit"] for lc in report["locked_checks"])
        mod_n = sum(len(lc.get("modified", [])) for lc in report["locked_checks"])
        state_str = "intact" if mod_n == 0 and not any(
            rf["type"].startswith("LOCKED_") for rf in report["red_flags"]
        ) else "ATTENTION"
        lines.append(
            f"- Locked tests audited: {c.get('locked_files', 0)} file(s) from {commits_str} ({state_str})"
        )

    if report.get("protocol_gates") is not None:
        lines.append(format_protocol_gates_line(report["protocol_gates"]))

    for hint in report["hints"]:
        lines.append(f"- **[hint]** {hint}")

    return "\n".join(lines)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    epilog = (
        "Pattern matching: literal substring by default (shell-safe); prefix `re:` for regex.\n"
        "Exit codes:\n"
        "  0  CLEAN (active probes clean), FACTS_ONLY (no audit probes ran), or --no-fail\n"
        "  2  ATTENTION (guard hit or assertion drop — NOT a script crash; inspect & verify)\n"
        "  1  ERROR (invalid args, empty/invalid pattern, missing git/repo, or unreachable --base/--head)\n\n"
        "Examples:\n"
        "  python verify_scope.py --repo . --base <sha>\n"
        "  python verify_scope.py --repo . --base <sha> --test-glob \"**/tests/*\" --interactive \"@click\" --guard \"#[ignore]\" --assert \"expect(\""
    )
    ap = KratosArgParser(
        description="Kratos zero-wordlist, self-guiding Git diff scope & verification radar",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    ap.add_argument("--base", default="", help="Base commit SHA/ref (default: HEAD~1)")
    ap.add_argument("--head", default="HEAD", help="Head commit SHA/ref (default: HEAD)")
    ap.add_argument("--worktree", action="store_true", help="Diff HEAD against current working tree (incl. untracked)")
    ap.add_argument("--test-glob", action="append", default=[], help="Case-sensitive glob matching test paths (repeatable)")
    ap.add_argument("--ignore-glob", action="append", default=[], help="Case-sensitive glob to exclude from scope (repeatable)")
    ap.add_argument(
        "--interactive",
        action="append",
        default=[],
        help="Pattern for interactive UI/CLI entrypoints in non-test added lines (literal or re:...; repeatable)",
    )
    ap.add_argument(
        "--guard",
        action="append",
        default=[],
        help="Forbidden added-line pattern such as skips or stubs; triggers exit 2 (literal or re:...; repeatable)",
    )
    ap.add_argument(
        "--assert",
        dest="assert_pats",
        action="append",
        default=[],
        help="Assertion pattern counted in --test-glob files (skips comment lines); net drop triggers exit 2",
    )
    ap.add_argument(
        "--locked-from",
        dest="locked_from",
        action="append",
        default=[],
        help="Red-test lock commit SHA/ref (repeatable); any byte edit/deletion to its locked files triggers exit 2",
    )
    ap.add_argument(
        "--locks-from-plan",
        dest="locks_from_plan",
        action="append",
        default=[],
        help="Read-only discover `[red_lock: <sha>]` anchors from plan.md (repeatable); flags removed/malformed locks",
    )
    ap.add_argument("--max-lines", type=int, default=800, help="Oversized file threshold (0 disables; default: 800)")
    ap.add_argument("--top", type=int, default=15, help="Max items per section in text mode (default: 15)")
    ap.add_argument("--no-hints", action="store_true", help="Suppress guidance hints when probes are omitted")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")
    ap.add_argument("--no-fail", action="store_true", help="Always exit 0 even when ATTENTION fires")
    args = ap.parse_args()

    try:
        if args.top < 1:
            raise RuntimeError(f"--top must be >= 1 (got {args.top}). Next: pass a positive integer.")
        if args.max_lines < 0:
            raise RuntimeError(
                f"--max-lines must be >= 0 (got {args.max_lines}). Next: pass 0 to disable or a positive integer."
            )
        interactive_m = [Matcher(p, "--interactive") for p in args.interactive]
        guard_m = [Matcher(p, "--guard") for p in args.guard]
        assert_m = [Matcher(p, "--assert", forbid_empty_match=True) for p in args.assert_pats]
        repo_root, base_sha, head_sha = resolve_refs(Path(args.repo), args.base, args.head, args.worktree)
        report = analyze(
            repo=repo_root,
            base_sha=base_sha,
            head_sha=head_sha,
            worktree=args.worktree,
            test_globs=args.test_glob,
            ignore_globs=args.ignore_glob,
            interactive_matchers=interactive_m,
            guard_matchers=guard_m,
            assert_matchers=assert_m,
            locked_from_refs=args.locked_from,
            max_lines=args.max_lines,
            no_hints=args.no_hints,
            no_fail=args.no_fail,
            locks_from_plan=args.locks_from_plan,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[verify_scope] error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_text(report, top_n=args.top))
    return 0 if (args.no_fail or not report["red_flags"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
