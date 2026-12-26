"""Pattern matchers, comment-stripping assertion counters, glob expanders, and blob probes."""

from __future__ import annotations

import fnmatch
from pathlib import Path
import re
import subprocess

from .git_core import EMPTY_TREE_SHA, _clean_git_env

COMMENT_LINE_RE = re.compile(r"^\s*(?://|--|/\*|\*(?:\s|$)|<!--|#(?!\[))")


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


def strip_comments_from_line(line: str) -> str:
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
            if i + 2 == n or line[i + 2].isspace() or line[i + 2] == "-":
                break
        if ch == "#":
            nxt = line[i + 1] if i + 1 < n else ""
            prv = line[i - 1] if i > 0 else ""
            if nxt not in ("[", "!", '"', "#") and prv not in (".", "&", "$"):
                break
        out.append(ch)
        i += 1
    return "".join(out)


def count_assertions(lines: list[str], matchers: list[Matcher]) -> int:
    """Count non-overlapping assertion matches per line across independent matchers (skips comments)."""
    total = 0
    for ln in lines:
        code = strip_comments_from_line(ln)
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
        pos += size + 1
        if obj_type == b"blob":
            counts[rel] = body.count(b"\n") + (0 if (not body or body.endswith(b"\n")) else 1)
        else:
            counts[rel] = 0
    return counts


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


def is_plain_text_blob(repo: Path, sha: str, rel: str, *, worktree: bool = False) -> bool:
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
