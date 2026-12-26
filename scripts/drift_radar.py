#!/usr/bin/env python3
"""Kratos Drift Radar: zero-wordlist Git fact compressor, anchor staleness & rejection index.

Purely mechanical (language-agnostic, no Conventional-Commit assumptions, no personal slang):
  - Repo churn baseline & relative burst outliers (via author timestamp %at, rebase-safe)
  - Watched ledger churn (default: kratos/decisions/ACTIVE.md, kratos/tracks/*/spec.md)
  - Knowledge-card anchor staleness ([Stale?] when anchored files changed/deleted)
  - Compact table of archived REJECTED-* decisions for semantic LLM bounce-back review

Exit codes:
  0 = CLEAN (no mechanical structural outlier triggered, or --no-fail set)
  2 = STAT_OUTLIER (extreme mechanical churn burst or watched-ledger thrashing; NOT a crash)
  1 = ERROR (invalid args, missing git/repo, or unreachable --since-sha)
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import fnmatch
import json
import math
import os
from pathlib import Path
import posixpath
import re
import statistics
import subprocess
import sys
import uuid

from protocol_gates import (
    PROTOCOL_REL,
    format_protocol_gates_line,
    parse_protocol_gates,
    read_protocol_worktree,
    skip_yaml_frontmatter,
    strip_html_comments_line,
)

DEFAULT_WATCH_GLOBS = ("kratos/decisions/ACTIVE.md", "kratos/tracks/*/spec.md")
DEFAULT_IGNORE_GLOBS = ("*.lock", "*-lock.json", "*-lock.yaml", "*.lockfile", ".work/*")
ANCHOR_RE = re.compile(r"^\s*anchors\s*:\s*\[([^\]]*)\]", re.IGNORECASE)
BACKLOG_COUNT_RE = re.compile(r"[\(（]\s*`?(\d+)\s*/\s*(\d+)`?\s*[\)）]")
BACKLOG_CAP_ONLY_RE = re.compile(r"[\(（]\s*`?(?:cap|上限)\s*[:：]?\s*(\d+)`?\s*[\)）]", re.IGNORECASE)
FENCE_OPEN_RE = re.compile(r"^(`{3,}|~{3,})")
TABLE_SEP_RE = re.compile(r"^\|\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?$")
LIST_ITEM_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+\S")


def _split_lf(text: str) -> list[str]:
    """Split strictly on CR/LF (never on Unicode/ASCII control separators like \\x1e, \\u2028)."""
    return re.split(r"\r?\n", text)


class KratosArgParser(argparse.ArgumentParser):
    """Ensure CLI usage/argument errors exit 1, never colliding with STAT_OUTLIER exit 2."""

    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        print(
            f"[drift_radar] invalid arguments: {message}\n"
            "Next: run with --help for valid flags and a 1-line example.",
            file=sys.stderr,
        )
        raise SystemExit(1)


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


def run_git(repo: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    clean_env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_STRIP}
    try:
        return subprocess.run(
            ["git", "-c", "core.quotepath=false", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=clean_env,
            timeout=15,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "git executable not found on PATH. Next: install git or inspect repo history manually."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"git {' '.join(args[:2])} timed out (>15s). Next: retry with smaller --days (e.g. --days 7)."
        ) from exc


def validate_repo_and_sha(repo: Path, since_sha: str) -> tuple[Path, bool]:
    """Validate repo & optional since_sha. Returns (repo_root, has_commits)."""
    if not repo.exists() or not repo.is_dir():
        raise RuntimeError(
            f"repo path does not exist or is not a directory: {repo}. "
            "Next: pass --repo <valid-git-root>."
        )
    chk = run_git(repo, ["rev-parse", "--is-inside-work-tree"])
    if chk.returncode != 0 or chk.stdout.strip() != "true":
        raise RuntimeError(
            f"not a git repository: {repo.resolve()}. "
            "Next: pass --repo <git-root> or fall back to manual history review."
        )
    top = run_git(repo, ["rev-parse", "--show-toplevel"])
    repo_root = Path(top.stdout.strip()) if (top.returncode == 0 and top.stdout.strip()) else repo.resolve()
    head = run_git(repo_root, ["rev-parse", "--verify", "HEAD"])
    if head.returncode != 0:
        if since_sha:
            raise RuntimeError(
                f"invalid --since-sha '{since_sha}' in a zero-commit repo. Next: omit --since-sha."
            )
        return repo_root, False
    if since_sha:
        ver = run_git(repo_root, ["rev-parse", "--verify", f"{since_sha}^{{commit}}"])
        if ver.returncode != 0:
            raise RuntimeError(
                f"invalid or unreachable --since-sha '{since_sha}' (possibly rebased/typo). "
                "Next: verify with `git rev-parse --verify <sha>`, or omit --since-sha and refresh `radar_since_sha` in kratos/tracks.md."
            )
    return repo_root, True


def parse_commits(repo: Path, days: int, since_sha: str = "", has_commits: bool = True) -> list[dict]:
    if not has_commits:
        return []
    nonce = uuid.uuid4().hex
    rec_sep = f"\x1eKR{nonce}\x1e"
    fld_sep = f"\x1fKR{nonce}\x1f"
    fmt = f"%H{fld_sep}%at{fld_sep}%ae{fld_sep}%s"
    git_args = ["log", f"--since={days}.days"]
    if since_sha:
        git_args.append(f"{since_sha}..HEAD")
    git_args.extend([f"--pretty=format:{rec_sep}{fmt}", "--numstat", "--no-renames", "--no-merges"])
    proc = run_git(repo, git_args)
    if proc.returncode != 0:
        err = proc.stderr.strip() or f"git {' '.join(git_args[:3])} failed"
        raise RuntimeError(f"{err}. Next: inspect repo with `git status` or retry with --days 7.")

    commits: list[dict] = []
    for block in proc.stdout.split(rec_sep):
        lines = [ln for ln in _split_lf(block) if ln.strip()]
        if not lines:
            continue
        parts = lines[0].split(fld_sep, 3)
        if len(parts) != 4:
            continue
        sha, ts_str, author, subject = parts
        try:
            ts_val = int(ts_str)
        except ValueError:
            continue
        files = []
        for ln in lines[1:]:
            cols = ln.split("\t", 2)
            if len(cols) != 3:
                continue
            added, deleted, path = cols
            if added == "-" and deleted == "-":
                continue  # Automatically skip binary files
            files.append(
                {
                    "path": path.replace("\\", "/"),
                    "added": int(added) if added.isdigit() else 0,
                    "deleted": int(deleted) if deleted.isdigit() else 0,
                }
            )
        commits.append(
            {
                "sha": sha[:8],
                "ts": ts_val,
                "author": author.strip().lower(),
                "subject": subject.strip(),
                "files": files,
            }
        )
    return commits


def max_in_window(timestamps: list[int], window_sec: int) -> tuple[int, int]:
    if not timestamps:
        return 0, 0
    s = sorted(timestamps)
    best_count, best_end = 0, s[0]
    left = 0
    for right, ts in enumerate(s):
        while ts - s[left] > window_sec:
            left += 1
        count = right - left + 1
        if count > best_count:
            best_count, best_end = count, ts
    return best_count, best_end


def matches_any_glob(path: str, globs: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatch(path, g) for g in globs)


def scan_rejected_decisions(repo: Path) -> list[dict]:
    """Return compact table of non-GRADUATED archived decisions ordered newest-first for semantic review."""
    d = repo / "kratos/decisions/archive"
    if not d.is_dir():
        return []

    last_ts_by_file: dict[str, int] = {}
    nonce = uuid.uuid4().hex
    rec_sep = f"\x1eKR{nonce}\x1e"
    log_proc = run_git(
        repo,
        [
            "log",
            "-m",
            "--first-parent",
            f"--format={rec_sep}%at",
            "--name-only",
            "--no-renames",
            "--",
            "kratos/decisions/archive",
        ],
    )
    if log_proc.returncode == 0:
        for block in log_proc.stdout.split(rec_sep):
            lines = [ln.strip() for ln in _split_lf(block) if ln.strip()]
            if len(lines) < 2:
                continue
            try:
                ts_val = int(lines[0])
            except ValueError:
                ts_val = 0
            for fpath in lines[1:]:
                norm = fpath.replace("\\", "/")
                if norm not in last_ts_by_file:
                    last_ts_by_file[norm] = ts_val

    entries: list[dict] = []
    for f in sorted(d.glob("*.md")):
        if f.name.upper().startswith("GRADUATED-"):
            continue
        try:
            raw_lines = _split_lf(f.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff"))[:35]
        except OSError:
            continue
        start_idx = skip_yaml_frontmatter(raw_lines)
        lines = raw_lines[start_idx:]
        title_raw = next((ln.lstrip("# ").strip() for ln in lines if ln.strip().startswith("#")), f.stem)
        title = re.sub(r"\s+", " ", title_raw).strip()[:100]
        premise_raw = next(
            (
                ln.strip()
                for ln in lines
                if ln.strip()
                and not ln.strip().startswith(("#", "---", "<!--"))
                and not ln.strip().lower().startswith("archived")
            ),
            "",
        )
        premise = re.sub(r"\s+", " ", premise_raw).strip()[:110]
        rel = f"kratos/decisions/archive/{f.name}"
        ts_val = last_ts_by_file.get(rel)
        if ts_val is None:
            try:
                ts_val = int(f.stat().st_mtime)
            except OSError:
                ts_val = 0
        entries.append(
            {
                "file": rel,
                "title": title,
                "premise": premise,
                "explicit_rejected": f.name.upper().startswith("REJECTED-"),
                "last_ts": ts_val,
            }
        )
    entries.sort(key=lambda e: (not e["explicit_rejected"], -e["last_ts"], e["file"]))
    return entries


def scan_stale_knowledge(repo: Path) -> list[dict]:
    """Flag knowledge cards whose optional `anchors: [path, ...]` were deleted or changed after the card.

    Batches Git calls: 1 `git log` for card SHAs + 1 `git diff --name-only` per unique card SHA
    (accurate across merge commits and immune to O(cards * anchors) subprocess overhead).
    """
    kdir = repo / "kratos/knowledge"
    if not kdir.is_dir():
        return []

    anchored_cards: list[tuple[str, list[str]]] = []
    for card in sorted(kdir.glob("*.md")):
        if card.name.lower() == "index.md":
            continue
        try:
            head = card.read_text(encoding="utf-8", errors="replace").splitlines()[:15]
        except OSError:
            continue
        anchors: list[str] = []
        for ln in head:
            m = ANCHOR_RE.match(ln)
            if m:
                anchors = [a.strip().strip("'\"`").replace("\\", "/") for a in m.group(1).split(",") if a.strip()]
                break
        if anchors:
            anchored_cards.append((card.relative_to(repo).as_posix(), anchors))

    if not anchored_cards:
        return []

    # Single git log scoped to kratos/knowledge (-m --first-parent handles cards updated in merge commits)
    card_last_sha: dict[str, str] = {}
    card_last_ts: dict[str, int] = {}
    needed_cards = {rel for rel, _ in anchored_cards}
    log_proc = run_git(
        repo,
        [
            "log",
            "-m",
            "--first-parent",
            "--format=%x1e%H%x1f%at",
            "--name-only",
            "--no-renames",
            "--",
            "kratos/knowledge",
        ],
    )
    if log_proc.returncode == 0:
        for block in log_proc.stdout.split("\x1e"):
            lines = [ln.strip() for ln in _split_lf(block) if ln.strip()]
            if not lines:
                continue
            hdr = lines[0].split("\x1f", 1)
            if len(hdr) != 2:
                continue
            sha, ts_s = hdr[0], hdr[1]
            ts_val = int(ts_s) if ts_s.isdigit() else 0
            for fpath in lines[1:]:
                norm = fpath.replace("\\", "/")
                if norm in needed_cards and norm not in card_last_sha:
                    card_last_sha[norm] = sha
                    card_last_ts[norm] = ts_val
            if len(card_last_sha) == len(needed_cards):
                break

    head_proc = run_git(repo, ["rev-parse", "--verify", "HEAD"])
    head_sha = head_proc.stdout.strip() if head_proc.returncode == 0 else ""

    # Deduplicate card SHAs and run 1 tree-to-tree `git diff --name-only` per unique SHA
    changed_since: dict[str, set[str]] = {}
    unique_shas = {sha for sha in card_last_sha.values() if sha}
    for sha in unique_shas:
        if sha == head_sha:
            changed_since[sha] = set()
            continue
        dp = run_git(repo, ["diff", "--name-only", "--no-renames", f"{sha}..HEAD"])
        if dp.returncode == 0:
            changed_since[sha] = {
                ln.strip().replace("\\", "/") for ln in dp.stdout.splitlines() if ln.strip()
            }
        else:
            changed_since[sha] = set()

    repo_res = repo.resolve()
    stale_ranked: list[tuple[int, int, str, list[str]]] = []
    for card_rel, anchors in anchored_cards:
        sha = card_last_sha.get(card_rel, "")
        changed_files = changed_since.get(sha, set()) if sha else set()
        changed_cmp = {cf.lower() for cf in changed_files} if os.name == "nt" else changed_files
        reasons: list[str] = []
        has_deleted = 0
        for anc in anchors:
            raw_anc = anc.replace("\\", "/").strip()
            if not raw_anc or raw_anc.startswith("/") or os.path.isabs(raw_anc) or re.match(r"^[A-Za-z]:", raw_anc):
                continue  # Never probe out-of-repo host filesystem paths
            anc_norm = posixpath.normpath(raw_anc)
            while anc_norm.startswith("./"):
                anc_norm = anc_norm[2:]
            anc_norm = anc_norm.rstrip("/")
            if (
                anc_norm in ("", ".")
                or anc_norm == ".."
                or anc_norm.startswith("../")
                or anc_norm.startswith("/")
                or os.path.isabs(anc_norm)
                or re.match(r"^[A-Za-z]:", anc_norm)
            ):
                continue
            try:
                anc_path = (repo_res / anc_norm).resolve()
            except OSError:
                continue
            if not anc_path.is_relative_to(repo_res):
                continue
            anc_key = anc_norm.lower() if os.name == "nt" else anc_norm
            if not anc_path.exists():
                has_deleted = 1
                reasons.append(f"deleted:{anc}")
            elif sha and (
                anc_key in changed_cmp
                or any(cf.startswith(f"{anc_key}/") for cf in changed_cmp)
            ):
                reasons.append(f"changed:{anc}")
        if reasons:
            stale_ranked.append((-has_deleted, -card_last_ts.get(card_rel, 0), card_rel, reasons))

    stale_ranked.sort(key=lambda item: (item[0], item[1], item[2]))
    return [{"card": rel, "reasons": reasons} for _, _, rel, reasons in stale_ranked]


def scan_backlog_status(repo: Path) -> dict | None:
    """Inspect optional kratos/BACKLOG.md for actual row count, cap proximity (>=80%), and count drift."""
    bf = repo / "kratos/BACKLOG.md"
    if not bf.is_file():
        return None
    try:
        raw = bf.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
    except OSError:
        return None

    lines = raw.splitlines()
    start_idx = skip_yaml_frontmatter(lines)

    header_count: int | None = None
    cap = 30
    found_heading = False
    in_fence_char = ""
    in_fence_len = 0
    in_html_comment = False
    in_table_body = False
    seen_first_table = False
    stop_counting = False
    actual_count = 0
    unparsed_list_items = 0

    for ln in lines[start_idx:]:
        s = ln.strip()
        if in_fence_char:
            if re.match(rf"^{re.escape(in_fence_char)}{{{in_fence_len},}}\s*$", s):
                in_fence_char = ""
                in_fence_len = 0
            continue
        if not in_html_comment:
            fm = FENCE_OPEN_RE.match(s)
            if fm and not (fm.group(1)[0] == "`" and "`" in s[len(fm.group(1)):]):
                in_fence_char = fm.group(1)[0]
                in_fence_len = len(fm.group(1))
                in_table_body = False
                continue
        visible, in_html_comment = strip_html_comments_line(ln, in_html_comment)
        vs = visible.strip()
        if not vs:
            continue  # Preserve in_table_body across standalone comments inside/around tables
        if not found_heading and vs.startswith("#"):
            found_heading = True
            count_hits = [
                m
                for m in BACKLOG_COUNT_RE.finditer(vs)
                if not (
                    len(m.group(1)) == 4
                    and 1900 <= int(m.group(1)) <= 2100
                    and 1 <= int(m.group(2)) <= 12
                )
            ]
            cap_hits = list(BACKLOG_CAP_ONLY_RE.finditer(vs))
            if cap_hits:
                # Explicit `(cap: N)` / `(上限: N)` always takes precedence over ambiguous `(A/B)` ratios.
                cap = int(cap_hits[-1].group(1))
            elif count_hits:
                header_count = int(count_hits[-1].group(1))
                cap = int(count_hits[-1].group(2))
            in_table_body = False
            continue
        if vs.startswith("#"):
            stop_counting = True
            in_table_body = False
            continue
        if stop_counting:
            continue
        if not vs.startswith("|"):
            if LIST_ITEM_RE.match(vs):
                unparsed_list_items += 1
            in_table_body = False
            continue
        if TABLE_SEP_RE.match(vs):
            if not seen_first_table:
                # Discard prose/rule bullets that appeared above the actual table header.
                unparsed_list_items = 0
            in_table_body = True
            seen_first_table = True
            continue
        if in_table_body and any(ch not in "| \t:-" for ch in vs):
            actual_count += 1

    near_threshold = 0 if cap <= 0 else max(1, math.ceil(cap * 0.8))
    if actual_count >= cap:
        status = "AT_CAP"
    elif actual_count >= near_threshold:
        status = "NEAR_CAP"
    else:
        status = "OK"

    return {
        "file": "kratos/BACKLOG.md",
        "actual_count": actual_count,
        "header_count": header_count,
        "cap": cap,
        "near_threshold": near_threshold,
        "status": status,
        "count_drift": header_count is not None and header_count != actual_count,
        "unparsed_list_items": unparsed_list_items,
    }


def scan_protocol_gates_status(repo: Path) -> dict | None:
    """Inspect optional kratos/PROTOCOL.md §5 for missing, unfilled, TBD, or bare N/A gates."""
    raw = read_protocol_worktree(repo)
    if raw is None:
        return None
    return parse_protocol_gates(raw)


def analyze(
    repo: Path,
    days: int,
    since_sha: str,
    watch_globs: tuple[str, ...],
    ignore_globs: tuple[str, ...],
) -> dict:
    repo, has_commits = validate_repo_and_sha(repo, since_sha)
    commits = parse_commits(repo, days, since_sha, has_commits)
    outliers: list[dict] = []

    authors = sorted({c["author"] for c in commits})
    by_day: dict[str, int] = defaultdict(int)
    git_reverts = []
    watch_ts: dict[str, list[int]] = defaultdict(list)
    file_stats: dict[str, dict] = defaultdict(lambda: {"ts": [], "added": 0, "deleted": 0})

    for c in commits:
        day_key = _fmt_day(c["ts"])
        by_day[day_key] += 1
        if c["subject"].startswith('Revert "'):
            git_reverts.append(c)
        for f in c["files"]:
            p = f["path"]
            if matches_any_glob(p, watch_globs):
                watch_ts[p].append(c["ts"])
            if matches_any_glob(p, ignore_globs):
                continue
            st = file_stats[p]
            st["ts"].append(c["ts"])
            st["added"] += f["added"]
            st["deleted"] += f["deleted"]

    active_days = max(len(by_day), 1)
    daily_counts = list(by_day.values()) or [0]
    median_daily = statistics.median(daily_counts)

    # Pure structural Outlier 1: Watched ledger thrashing (>=3 edits in 48h)
    watch_churn = []
    for path, tss in sorted(watch_ts.items()):
        peak48, end_ts = max_in_window(tss, 48 * 3600)
        watch_churn.append({"file": path, "edits_window": len(tss), "peak_48h": peak48, "peak_end": fmt_ts(end_ts)})
        if peak48 >= 3:
            outliers.append(
                {
                    "type": "LEDGER_THRASH",
                    "peak": peak48,
                    "detail": f"watched ledger `{path}` edited {peak48}x within 48h (peak ending {fmt_ts(end_ts)})",
                }
            )
    watch_churn.sort(key=lambda w: (-w["peak_48h"], -w["edits_window"]))

    # Pure structural Outlier 2: Native git Revert cluster (>=2 native reverts in 48h)
    rev_peak48, rev_end = max_in_window([c["ts"] for c in git_reverts], 48 * 3600)
    if rev_peak48 >= 2:
        outliers.append(
            {
                "type": "NATIVE_REVERT_CLUSTER",
                "peak": rev_peak48,
                "detail": f"{rev_peak48} native `git revert` commits within 48h (peak ending {fmt_ts(rev_end)})",
                "samples": [f"{c['sha']} {c['subject']}" for c in git_reverts[:4]],
            }
        )

    # Pure structural Outlier 3: Repo-relative file hotspot concentration & ping-pong churn
    all_file_touches = [len(st["ts"]) for st in file_stats.values()]
    median_touches = statistics.median(all_file_touches) if all_file_touches else 0
    hotspots = []
    hotspot_outliers = []
    for path, st in file_stats.items():
        touches = len(st["ts"])
        peak7, end_ts = max_in_window(st["ts"], 7 * 24 * 3600)
        ratio = round(touches / max(median_touches, 1), 1)
        churn = st["added"] + st["deleted"]
        pingpong = round(min(st["added"], st["deleted"]) / max(st["added"], st["deleted"], 1), 2)
        entry = {
            "file": path,
            "touches": touches,
            "peak_7d": peak7,
            "vs_median": ratio,
            "added": st["added"],
            "deleted": st["deleted"],
            "pingpong": pingpong,
            "peak_end": fmt_ts(end_ts),
        }
        hotspots.append(entry)
        # Relative outlier: far above repo median AND meaningful volume with sub-linear team scaling
        author_scale = max(len(authors), 1)
        min_peak7 = max(12, round(8 * math.sqrt(author_scale)))
        if peak7 >= min_peak7 and ratio >= 6.0 and pingpong >= 0.35 and churn >= 200:
            hotspot_outliers.append(
                {
                    "type": "HOTSPOT_CHURN_OUTLIER",
                    "peak": peak7,
                    "detail": (
                        f"`{path}` {peak7}x/7d ({ratio}x repo median, +{st['added']}/-{st['deleted']} "
                        f"pingpong={pingpong}, peak ending {fmt_ts(end_ts)})"
                    ),
                }
            )
    hotspots.sort(key=lambda h: (-h["peak_7d"], -h["touches"], -(h["added"] + h["deleted"])))
    hotspot_outliers.sort(key=lambda o: -o["peak"])
    outliers.extend(hotspot_outliers)

    rejected = scan_rejected_decisions(repo)
    stale_cards = scan_stale_knowledge(repo)
    backlog = scan_backlog_status(repo)
    protocol_gates = scan_protocol_gates_status(repo)

    return {
        "repo": str(repo.resolve()),
        "window_days": days,
        "since_sha": since_sha or None,
        "commits_scanned": len(commits),
        "authors": len(authors),
        "active_days": active_days,
        "median_commits_per_active_day": median_daily,
        "native_reverts": len(git_reverts),
        "outliers": outliers,
        "watched_ledger": watch_churn[:5],
        "top_hotspots": hotspots[:5],
        "stale_knowledge": stale_cards,
        "rejected_decisions": rejected,
        "backlog": backlog,
        "protocol_gates": protocol_gates,
    }


def _fmt_day(ts: int) -> str:
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
    except (OSError, OverflowError, ValueError):
        return f"ts:{ts}"


def fmt_ts(ts: int) -> str:
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%MZ")
    except (OSError, OverflowError, ValueError):
        return f"ts:{ts}"


def render_text(report: dict, top_n: int = 5) -> str:
    scope_note = f", since {report['since_sha']}" if report.get("since_sha") else ""
    lines = [
        f"# Kratos Drift Radar ({report['window_days']}d window{scope_note})",
        (
            f"- Baseline: {report['commits_scanned']} commits | {report['authors']} author(s) | "
            f"median {report['median_commits_per_active_day']}/active-day | {report['native_reverts']} native revert(s)"
        ),
    ]
    outliers = report["outliers"]
    if outliers:
        grouped: dict[str, list[dict]] = defaultdict(list)
        for o in outliers:
            grouped[o["type"]].append(o)
        lines.append(
            f"- **STATUS: STAT_OUTLIER (exit 2 — {len(outliers)} structural outlier(s); NOT a crash, review semantically with human)**"
        )
        for typ, items in grouped.items():
            for o in items[:top_n]:
                lines.append(f"  - [{typ}] {o['detail']}")
                for s in o.get("samples", [])[:3]:
                    lines.append(f"    - `{s}`")
            if len(items) > top_n:
                lines.append(f"  - [{typ}] ... +{len(items) - top_n} more (use `--json`)")
    else:
        lines.append("- **STATUS: CLEAN (exit 0 — no mechanical churn outlier)**")

    if report["top_hotspots"]:
        lines.append("- Top churn hotspots (by 7d peak, relative to repo median):")
        for h in report["top_hotspots"][:top_n]:
            lines.append(
                f"  - `{h['file']}` ({h['peak_7d']}x/7d, {h['vs_median']}x median, +{h['added']}/-{h['deleted']}, pingpong={h['pingpong']})"
            )
    if report["stale_knowledge"]:
        total_stale = len(report["stale_knowledge"])
        lines.append(
            f"- Stale knowledge cards (`[Stale?]` — {total_stale} total; anchored files changed/deleted):"
        )
        for s in report["stale_knowledge"][:top_n]:
            lines.append(f"  - `{s['card']}` -> {', '.join(s['reasons'])}")
        if total_stale > top_n:
            lines.append(f"  - ... +{total_stale - top_n} more (use `--json`)")
    if report["rejected_decisions"]:
        lines.append(f"- Archived rejections ({len(report['rejected_decisions'])} — LLM must check semantic bounce-back):")
        for r in report["rejected_decisions"][:10]:
            prem = f" — {r['premise']}" if r["premise"] else ""
            lines.append(f"  - `{r['file']}` | {r['title']}{prem}")
        if len(report["rejected_decisions"]) > 10:
            lines.append(f"  - ... +{len(report['rejected_decisions']) - 10} more (use `--json`)")
    bl = report.get("backlog")
    if bl is not None:
        tags: list[str] = []
        if bl["status"] == "AT_CAP":
            tags.append("AT_CAP — notify human before adding; metabolize or raise cap")
        elif bl["status"] == "NEAR_CAP":
            tags.append("NEAR_CAP >= 80% — notify human to triage/metabolize or adjust cap")
        if bl["count_drift"]:
            tags.append(
                f"COUNT_DRIFT: header={bl['header_count']} != actual={bl['actual_count']} — sync title count"
            )
        if bl.get("unparsed_list_items", 0) > 0:
            tags.append(
                f"UNPARSED_LIST_ITEMS: {bl['unparsed_list_items']} list item(s) ignored — use Markdown table rows so cap is enforced"
            )
        suffix = f" **[{' | '.join(tags)}]**" if tags else " (OK)"
        lines.append(f"- Backlog (`{bl['file']}`): {bl['actual_count']} / {bl['cap']}{suffix}")
    pg = report.get("protocol_gates")
    if pg is not None:
        lines.append(format_protocol_gates_line(pg))
    return "\n".join(lines)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    epilog = (
        "Exit codes:\n"
        "  0  CLEAN (no mechanical churn outlier, or --no-fail set)\n"
        "  2  STAT_OUTLIER (structural churn/ledger burst — NOT a script crash; inspect & calibrate)\n"
        "  1  ERROR (invalid args, missing git/repo, or unreachable --since-sha)\n\n"
        "Example:\n"
        "  python drift_radar.py --repo . --days 14 --since-sha <resolved_sha>"
    )
    ap = KratosArgParser(
        description="Kratos zero-wordlist Git fact compressor & staleness/rejection radar",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    ap.add_argument("--days", type=int, default=14, help="Lookback window in days (default: 14)")
    ap.add_argument(
        "--since-sha",
        default="",
        help="Optional commit SHA after which to scan (mutes resolved storms; knowledge & rejections still shown)",
    )
    ap.add_argument(
        "--watch",
        action="append",
        default=[],
        help="Extra glob(s) to watch for 48h thrashing (default watches kratos ACTIVE.md & spec.md)",
    )
    ap.add_argument(
        "--ignore-glob",
        action="append",
        default=[],
        help="Extra glob(s) to ignore in hotspot stats (binaries & common lockfiles auto-ignored)",
    )
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")
    ap.add_argument("--no-fail", action="store_true", help="Always exit 0 even when STAT_OUTLIER fires")
    args = ap.parse_args()

    watch_globs = DEFAULT_WATCH_GLOBS + tuple(args.watch)
    ignore_globs = DEFAULT_IGNORE_GLOBS + tuple(args.ignore_glob)
    try:
        report = analyze(Path(args.repo), args.days, args.since_sha, watch_globs, ignore_globs)
    except Exception as exc:  # noqa: BLE001
        print(f"[drift_radar] error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_text(report))
    return 0 if (args.no_fail or not report["outliers"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
