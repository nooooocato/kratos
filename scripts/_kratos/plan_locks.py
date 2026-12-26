"""Read-only `[red_lock: <sha>]` parser and plan-history anchor auditor."""

from __future__ import annotations

import os
from pathlib import Path
import re

from .git_core import EMPTY_TREE_SHA, HEX_SHA_RE, run_git, split_lf_lines

_INLINE_OR_COMMENT_RE = re.compile(r"(`+)[^\n`]*?\1|<!--.*?-->", re.DOTALL)
PLAN_RED_LOCK_RE = re.compile(r"\[red_lock\s*:\s*([^\]\n]*)\]", re.IGNORECASE)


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
            continue
        if HEX_SHA_RE.match(raw_val):
            low = raw_val.lower()
            if low not in seen:
                seen.add(low)
                valid.append(low)
        else:
            malformed.append(m.group(0))
    return valid, malformed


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


def _scan_plan_history_locks(
    repo: Path,
    base_sha: str,
    target_rev: str,
    git_path: str,
    exclude_commit: str | None = None,
) -> tuple[list[str], bool]:
    """Scan `--follow` commit history of `git_path` across base..target (catches renames & mid-track delete)."""
    log_range = target_rev if base_sha == EMPTY_TREE_SHA else f"{base_sha}..{target_rev}"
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


def resolve_plan_locks(
    repo: Path,
    base_sha: str,
    head_sha: str,
    worktree: bool,
    plan_paths: list[str],
) -> tuple[list[str], list[str], list[dict]]:
    """Read `[red_lock: <sha>]` from plan files and flag malformed or removed lock anchors."""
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
            norm_rel = Path(os.path.normpath(raw_p)).as_posix()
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
