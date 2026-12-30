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
  - `--review-fix`           Emit non-blocking `REFLOW_REQUIRED` advisory if fix commits/files exceed budget

Exit codes:
  0 = CLEAN (active probes clean), FACTS_ONLY (no --guard or --assert+--test-glob ran), or --no-fail
  2 = ATTENTION (caller-supplied --guard hit or --assert net drop; NOT a script crash)
  1 = ERROR (invalid args, invalid/empty pattern, missing git/repo, or unreachable --base/--head)
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _kratos.git_core import (  # noqa: E402, F401
    EMPTY_TREE_SHA,
    HEX_SHA_RE,
    GitResult,
    run_git,
    split_lf_lines,
)
from _kratos.plan_locks import parse_plan_red_locks, resolve_plan_locks  # noqa: E402, F401
from _kratos.scope_audit import (  # noqa: E402, F401
    DIFF_BASE_ARGS,
    HUNK_RE,
    audit_live_and_inflight_state,
    build_hints,
    collect_diff_and_untracked,
    run_text_probes,
)
from _kratos.scope_probes import (  # noqa: E402, F401
    Matcher,
    count_assertions,
    count_lines_from_commit,
    matches_any_glob,
)
from locked_tests import audit_locked_commits  # noqa: E402
from protocol_gates import (  # noqa: E402
    PROTOCOL_REL,
    detect_protocol_gate_upgrades,
    diff_protocol_gates,
    format_protocol_gates_line,
    parse_protocol_gates,
    read_protocol_worktree,
)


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
        if base and base != "HEAD":
            raise RuntimeError(
                "cannot combine --worktree with non-HEAD --base. "
                "Next: omit --base (or pass --base HEAD) to diff HEAD against working tree, or omit --worktree for commit range."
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


def _resolve_exact_lock_shas(repo: Path, refs: list[str]) -> set[str]:
    """Resolve commit refs to full 40-char lowercase SHAs (prevents symbolic prefix collisions)."""
    out: set[str] = set()
    for ref in refs:
        if not ref:
            continue
        res = run_git(repo, ["rev-parse", "--verify", f"{ref}^{{commit}}"])
        if res.returncode == 0:
            sha = res.stdout.strip().lower()
            if len(sha) == 40:
                out.add(sha)
    return out


def _count_fix_commits(
    repo: Path,
    base_sha: str,
    head_sha: str,
    worktree: bool,
    has_changes: bool,
    *,
    ignore_globs: list[str] | None = None,
    locked_shas: set[str] | None = None,
) -> int:
    """Count code-fix commits in `base_sha..head_sha` (or 1/0 in `--worktree` mode).

    Uses `--first-parent -m --no-renames` so mainline merge commits carrying code and
    `git mv` into `kratos/` are accurately counted, while pure `kratos/` governance commits,
    pure `--ignore-glob` commits, and exact registered `[red_lock]` commits are excluded.
    """
    if worktree:
        return 1 if has_changes else 0
    if base_sha == head_sha:
        return 0
    rev_arg = head_sha if base_sha == EMPTY_TREE_SHA else f"{base_sha}..{head_sha}"
    res = run_git(
        repo,
        ["log", "--first-parent", "-m", "--no-renames", "--format=%x1e%H", "--name-only", "-z", rev_arg],
    )
    if res.returncode != 0:
        return 0
    exact_locks = {s.lower() for s in (locked_shas or set()) if len(s) == 40}
    ign = ignore_globs or []
    count = 0
    for block in res.stdout.split("\x1e"):
        if not block:
            continue
        parts = [p for p in block.split("\x00") if p]
        if not parts:
            continue
        sha = parts[0].strip().lower()
        if sha in exact_locks:
            continue
        files = [f.strip("\r\n").replace("\\", "/") for f in parts[1:] if f.strip("\r\n")]
        if not files:
            continue
        has_code_file = any(
            not f.startswith("kratos/") and not (ign and matches_any_glob(f, ign))
            for f in files
        )
        if has_code_file:
            count += 1
    return count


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
    ignore_work_untracked: bool = True,
    review_fix: bool = False,
    max_fix_commits: int = 2,
    max_fix_files: int = 10,
) -> dict:
    (
        status_by_file,
        ignored_count,
        numstat,
        added_by_file,
        removed_by_file,
        line_counts,
        staged_added_by_file,
        staged_removed_by_file,
        staged_binary_files,
    ) = collect_diff_and_untracked(
        repo,
        base_sha,
        head_sha,
        worktree,
        ignore_globs,
        ignore_work_untracked=ignore_work_untracked,
    )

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

        cur_lines = line_counts.get(rel, 0)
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
    oversized_files.sort(key=lambda x: -x["lines"])

    (
        interactive_hits,
        red_flags,
        audited_text_test_files,
        total_assert_added,
        total_assert_removed,
    ) = run_text_probes(
        repo,
        base_sha,
        head_sha,
        worktree,
        status_by_file,
        numstat,
        added_by_file,
        removed_by_file,
        test_files,
        non_test_files,
        interactive_matchers,
        guard_matchers,
        assert_matchers,
        staged_added_by_file=staged_added_by_file,
        staged_removed_by_file=staged_removed_by_file,
        staged_binary_files=staged_binary_files,
    )
    hints = build_hints(
        no_hints=no_hints,
        status_by_file=status_by_file,
        ignored_count=ignored_count,
        ext_counts=ext_counts,
        test_globs=test_globs,
        test_files=test_files,
        interactive_matchers=interactive_matchers,
        guard_matchers=guard_matchers,
        assert_matchers=assert_matchers,
    )
    auditing_live, live_flags = audit_live_and_inflight_state(
        repo,
        base_sha,
        head_sha,
        worktree,
        ignore_inflight_markers=ignore_inflight_markers,
        ignore_work_untracked=ignore_work_untracked,
    )
    red_flags.extend(live_flags)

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

    plan_labels, plan_lock_shas, plan_lock_flags = resolve_plan_locks(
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

    reflow_notices: list[dict] = []
    fix_commits: int | None = None
    if review_fix:
        fix_commits = _count_fix_commits(
            repo,
            base_sha,
            head_sha,
            worktree,
            bool(status_by_file),
            ignore_globs=ignore_globs,
            locked_shas=_resolve_exact_lock_shas(repo, merged_lock_refs),
        )
        changed_n = len(status_by_file)
        reasons: list[str] = []
        if fix_commits > max_fix_commits:
            reasons.append(f"commits={fix_commits} > {max_fix_commits}")
        if changed_n > max_fix_files:
            reasons.append(f"files={changed_n} > {max_fix_files}")
        if reasons:
            reflow_notices.append(
                {
                    "type": "REFLOW_REQUIRED",
                    "commits": fix_commits,
                    "max_fix_commits": max_fix_commits,
                    "files": changed_n,
                    "max_fix_files": max_fix_files,
                    "detail": (
                        f"Review Fixes exceeded budget ({', '.join(reasons)}); "
                        "consider returning to `kratos-work` or opening a follow-up Track "
                        "instead of stacking ad-hoc review patches."
                    ),
                }
            )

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
            "review_fix": review_fix,
            "max_fix_commits": max_fix_commits,
            "max_fix_files": max_fix_files,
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
            "reflow_notices": len(reflow_notices),
            **({"fix_commits": fix_commits} if fix_commits is not None else {}),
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
        "reflow_notices": reflow_notices,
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
    rf_n = c.get("reflow_notices", len(report.get("reflow_notices", [])))
    suffix_parts: list[str] = []
    if up_n:
        suffix_parts.append(f"+{up_n} PROTOCOL_GATE_UPGRADED (inspect)")
    if rf_n:
        suffix_parts.append(f"+{rf_n} REFLOW_REQUIRED (advisory)")
    up_suffix = f"; {'; '.join(suffix_parts)}" if suffix_parts else ""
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

    if report.get("reflow_notices"):
        lines.append(
            "- Review-fix reflow advisory (non-blocking — consider returning to kratos-work or opening a follow-up Track):"
        )
        for rn in report["reflow_notices"]:
            lines.append(f"  - [{rn['type']}] {rn['detail']}")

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
        '  python verify_scope.py --repo . --base <sha> --test-glob "**/tests/*" --interactive "@click" --guard "#[ignore]" --assert "expect("'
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
    ap.add_argument(
        "--review-fix",
        action="store_true",
        help="Emit non-blocking REFLOW_REQUIRED advisory when Review Fixes exceed commit/file budget",
    )
    ap.add_argument(
        "--max-fix-commits",
        type=int,
        default=2,
        help="Max non-merge commits before REFLOW_REQUIRED advisory (with --review-fix; default: 2)",
    )
    ap.add_argument(
        "--max-fix-files",
        type=int,
        default=10,
        help="Max changed files before REFLOW_REQUIRED advisory (with --review-fix; default: 10)",
    )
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
        if args.max_fix_commits < 1:
            raise RuntimeError(
                f"--max-fix-commits must be >= 1 (got {args.max_fix_commits}). Next: pass a positive integer."
            )
        if args.max_fix_files < 1:
            raise RuntimeError(
                f"--max-fix-files must be >= 1 (got {args.max_fix_files}). Next: pass a positive integer."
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
            review_fix=args.review_fix,
            max_fix_commits=args.max_fix_commits,
            max_fix_files=args.max_fix_files,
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
