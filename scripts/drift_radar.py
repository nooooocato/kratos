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
from pathlib import Path
import re
import statistics
import subprocess
import sys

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
FENCE_OPEN_RE = re.compile(r"^(`{3,}|~{3,})")
TABLE_SEP_RE = re.compile(r"^\|\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?$")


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


def run_git(repo: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-c", "core.quotepath=false", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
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
    fmt = "%H%x1f%at%x1f%ae%x1f%s"
    git_args = ["log", f"--since={days}.days"]
    if since_sha:
        git_args.append(f"{since_sha}..HEAD")
    git_args.extend([f"--pretty=format:%x1e{fmt}", "--numstat", "--no-renames", "--no-merges"])
    proc = run_git(repo, git_args)
    if proc.returncode != 0:
        err = proc.stderr.strip() or f"git {' '.join(git_args[:3])} failed"
        raise RuntimeError(f"{err}. Next: inspect repo with `git status` or retry with --days 7.")

    commits: list[dict] = []
    for block in proc.stdout.split("\x1e"):
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        parts = lines[0].split("\x1f", 3)
        if len(parts) != 4:
            continue
        sha, ts_str, author, subject = parts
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
                "ts": int(ts_str),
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
    """Return compact table of non-GRADUATED archived decisions for LLM semantic review."""
    d = repo / "kratos/decisions/archive"
    if not d.is_dir():
        return []
    entries: list[dict] = []
    for f in sorted(d.glob("*.md")):
        if f.name.upper().startswith("GRADUATED-"):
            continue
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()[:25]
        except OSError:
            continue
        title = next((ln.lstrip("# ").strip() for ln in lines if ln.strip().startswith("#")), f.stem)
        premise = next(
            (
                ln.strip()
                for ln in lines
                if ln.strip()
                and not ln.strip().startswith(("#", "---", "<!--"))
                and not ln.strip().lower().startswith("archived")
            ),
            "",
        )
        entries.append(
            {
                "file": f"kratos/decisions/archive/{f.name}",
                "title": title,
                "premise": premise[:110],
                "explicit_rejected": f.name.upper().startswith("REJECTED-"),
            }
        )
    entries.sort(key=lambda e: (not e["explicit_rejected"], e["file"]))
    return entries


def scan_stale_knowledge(repo: Path) -> list[dict]:
    """Flag knowledge cards whose optional `anchors: [path, ...]` were deleted or changed after the card."""
    kdir = repo / "kratos/knowledge"
    if not kdir.is_dir():
        return []
    stale: list[dict] = []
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
                anchors = [a.strip().strip("'\"`") for a in m.group(1).split(",") if a.strip()]
                break
        if not anchors:
            continue
        card_rel = card.relative_to(repo).as_posix()
        card_sha_proc = run_git(repo, ["log", "-1", "--format=%H", "--", card_rel])
        card_sha = card_sha_proc.stdout.strip() if card_sha_proc.returncode == 0 else ""

        reasons: list[str] = []
        for anc in anchors:
            anc_path = repo / anc
            if not anc_path.exists():
                reasons.append(f"deleted:{anc}")
            elif card_sha:
                cnt_proc = run_git(repo, ["rev-list", "--count", f"{card_sha}..HEAD", "--", anc])
                cnt = int(cnt_proc.stdout.strip()) if cnt_proc.stdout.strip().isdigit() else 0
                if cnt > 0:
                    reasons.append(f"changed({cnt}x):{anc}")
        if reasons:
            stale.append({"card": card_rel, "reasons": reasons})
    return stale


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
    actual_count = 0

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
            matches = BACKLOG_COUNT_RE.findall(vs)
            if matches:
                header_count = int(matches[-1][0])
                cap = int(matches[-1][1])
            in_table_body = False
            continue
        if not vs.startswith("|"):
            in_table_body = False
            continue
        if TABLE_SEP_RE.match(vs):
            in_table_body = True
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
        day_key = datetime.fromtimestamp(c["ts"], tz=timezone.utc).strftime("%Y-%m-%d")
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
        # Relative outlier: far above repo median AND meaningful volume scaled by team size
        author_scale = max(len(authors), 1)
        if peak7 >= max(10 * author_scale, 12) and ratio >= 6.0 and pingpong >= 0.35 and churn >= 200:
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


def fmt_ts(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%MZ")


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
        lines.append(f"- Stale knowledge cards (`[Stale?]` — anchored files changed/deleted):")
        for s in report["stale_knowledge"][:top_n]:
            lines.append(f"  - `{s['card']}` -> {', '.join(s['reasons'])}")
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
