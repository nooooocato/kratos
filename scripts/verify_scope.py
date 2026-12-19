#!/usr/bin/env python3
"""Kratos Verify Scope: zero-wordlist, self-guiding Git diff scope & verification radar.

Pure Python stdlib (zero external deps, zero hardcoded language/framework wordlists).
Emits mechanical Git facts by default, and prompts the calling LLM with concrete flags
to supply stack-accurate patterns for THIS repo (`literal` by default; prefix `re:` for regex):
  - `--test-glob <glob>`     Partition changed files into test vs non-test (repeatable)
  - `--interactive <pat>`    Extract added/changed UI/CLI interaction points (repeatable)
  - `--guard <pat>`          Flag forbidden added tokens such as skips/stubs (exit 2)
  - `--assert <pat>`         Check net assertion drops in `--test-glob` files, incl. deleted tests (exit 2)
  - `--ignore-glob <glob>`   Exclude generated/lock/trivial paths from scope lists (repeatable)

Exit codes:
  0 = CLEAN (no mechanical red flags triggered, or --no-fail set)
  2 = ATTENTION (caller-supplied --guard hit or --assert net drop; NOT a script crash)
  1 = ERROR (invalid args, invalid regex, missing git/repo, or unreachable --base/--head)
"""

from __future__ import annotations

import argparse
from collections import Counter
import fnmatch
import json
from pathlib import Path
import re
import subprocess
import sys

EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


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

    def __init__(self, raw: str, flag_name: str) -> None:
        self.raw = raw
        if raw.startswith("re:"):
            expr = raw[3:]
            try:
                self._rx: re.Pattern[str] | None = re.compile(expr)
            except re.error as exc:
                raise RuntimeError(
                    f"invalid regex in {flag_name} '{raw}': {exc}. "
                    f"Next: fix regex syntax after 're:' or omit 're:' for literal substring match."
                ) from exc
            self._lit = ""
        else:
            self._rx = None
            self._lit = raw

    def matches(self, line: str) -> bool:
        if self._rx is not None:
            return bool(self._rx.search(line))
        return self._lit in line

    def count(self, line: str) -> int:
        if self._rx is not None:
            return len(self._rx.findall(line))
        return line.count(self._lit) if self._lit else 0


def run_git(repo: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("git executable not found on PATH. Next: install git.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"git {' '.join(args[:2])} timed out (>20s). Next: narrow --base range."
        ) from exc


def resolve_refs(repo: Path, base: str, head: str, worktree: bool) -> tuple[str, str]:
    if not repo.exists() or not repo.is_dir():
        raise RuntimeError(f"repo path does not exist: {repo}. Next: pass --repo <git-root>.")
    chk = run_git(repo, ["rev-parse", "--is-inside-work-tree"])
    if chk.returncode != 0 or chk.stdout.strip() != "true":
        raise RuntimeError(f"not a git repository: {repo.resolve()}. Next: pass --repo <git-root>.")

    if worktree:
        h = run_git(repo, ["rev-parse", "--verify", "HEAD^{commit}"])
        if h.returncode != 0:
            raise RuntimeError("HEAD is unborn. Next: make an initial commit first.")
        return h.stdout.strip()[:12], "WORKTREE"

    h = run_git(repo, ["rev-parse", "--verify", f"{head}^{{commit}}"])
    if h.returncode != 0:
        raise RuntimeError(f"invalid --head '{head}'. Next: verify with `git rev-parse --verify <rev>`.")
    head_sha = h.stdout.strip()

    if base:
        if base == EMPTY_TREE_SHA:
            base_sha = EMPTY_TREE_SHA
        else:
            b = run_git(repo, ["rev-parse", "--verify", f"{base}^{{commit}}"])
            if b.returncode != 0:
                raise RuntimeError(
                    f"invalid or unreachable --base '{base}'. "
                    "Next: pass a valid commit SHA (e.g. --base HEAD~1 or track base SHA)."
                )
            base_sha = b.stdout.strip()
    else:
        parent = run_git(repo, ["rev-parse", "--verify", f"{head_sha}~1^{{commit}}"])
        base_sha = parent.stdout.strip() if parent.returncode == 0 else EMPTY_TREE_SHA

    return base_sha[:12], head_sha[:12]


def matches_any_glob(path: str, globs: list[str]) -> bool:
    name = Path(path).name
    return any(fnmatch.fnmatch(path, g) or fnmatch.fnmatch(name, g) for g in globs)


def analyze(
    repo: Path,
    base: str,
    head: str,
    worktree: bool,
    test_globs: list[str],
    ignore_globs: list[str],
    interactive_matchers: list[Matcher],
    guard_matchers: list[Matcher],
    assert_matchers: list[Matcher],
    max_lines: int,
    no_hints: bool,
) -> dict:
    diff_range = [base] if worktree else [f"{base}..{head}"]

    ns_proc = run_git(repo, ["diff", "--name-status", "--no-renames", *diff_range])
    if ns_proc.returncode != 0:
        raise RuntimeError(f"git diff --name-status failed: {ns_proc.stderr.strip()}")
    status_by_file: dict[str, str] = {}
    for ln in ns_proc.stdout.splitlines():
        cols = ln.split("\t", 1)
        if len(cols) == 2:
            rel = cols[1].replace("\\", "/")
            if not matches_any_glob(rel, ignore_globs):
                status_by_file[rel] = cols[0].strip()

    num_proc = run_git(repo, ["diff", "--numstat", "--no-renames", *diff_range])
    if num_proc.returncode != 0:
        raise RuntimeError(f"git diff --numstat failed: {num_proc.stderr.strip()}")
    numstat: dict[str, tuple[int, int, bool]] = {}
    for ln in num_proc.stdout.splitlines():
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

    udiff_proc = run_git(repo, ["diff", "-U0", "--no-renames", *diff_range])
    if udiff_proc.returncode != 0:
        raise RuntimeError(f"git diff failed: {udiff_proc.stderr.strip()}")

    cur_file = ""
    old_file = ""
    new_line = 0
    added_by_file: dict[str, list[tuple[int, str]]] = {}
    removed_by_file: dict[str, list[str]] = {}

    for raw in udiff_proc.stdout.splitlines():
        if raw.startswith("--- a/"):
            old_file = raw[6:].replace("\\", "/")
            continue
        if raw.startswith("--- /dev/null"):
            old_file = ""
            continue
        if raw.startswith("+++ b/"):
            rel = raw[6:].replace("\\", "/")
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
            new_line = int(m.group(1))
            continue
        if not cur_file:
            continue
        if raw.startswith("+") and not raw.startswith("+++"):
            added_by_file.setdefault(cur_file, []).append((new_line, raw[1:]))
            new_line += 1
        elif raw.startswith("-") and not raw.startswith("---"):
            removed_by_file.setdefault(cur_file, []).append(raw[1:])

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

        cur_lines = 0
        if st != "D" and not is_bin:
            fp = repo / rel
            if fp.is_file():
                try:
                    cur_lines = sum(1 for _ in fp.open("r", encoding="utf-8", errors="replace"))
                except OSError:
                    cur_lines = 0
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

    if assert_matchers and test_files:
        for tf in test_files:
            add_a = sum(
                m.count(txt) for _, txt in added_by_file.get(tf, []) for m in assert_matchers
            )
            rem_a = sum(
                m.count(txt) for txt in removed_by_file.get(tf, []) for m in assert_matchers
            )
            if rem_a > add_a:
                red_flags.append(
                    {
                        "type": "ASSERTION_DROP",
                        "file": tf,
                        "line": None,
                        "detail": f"`{tf}` net assertion drop (-{rem_a} / +{add_a})",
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
        elif missing:
            ext_summary = ", ".join(f"{k}({v})" for k, v in ext_counts.most_common(6))
            hints.append(
                f"Detected extensions: {ext_summary}. Zero hardcoded wordlists — re-run by repeating flags as needed: "
                f"{' / '.join(missing)} "
                "(scope: --interactive=non-test `+` lines, --guard=all `+` lines, --assert=`-`/`+` in --test-glob; "
                "literal by default, `re:` for regex; fnmatch `*` spans `/`; `--no-hints` for pure-facts)."
            )

    oversized_files.sort(key=lambda x: -x["lines"])
    status = "ATTENTION" if red_flags else "CLEAN"
    return {
        "repo": str(repo.resolve()),
        "base": base,
        "head": head,
        "status": status,
        "extensions": dict(ext_counts.most_common()),
        "counts": {
            "total_files": len(status_by_file),
            "non_test": len(non_test_files),
            "tests": len(test_files),
            "deleted": len(deleted_files),
            "interactive_hits": len(interactive_hits),
            "red_flags": len(red_flags),
        },
        "files": all_files,
        "test_files": test_files,
        "non_test_files": non_test_files,
        "deleted_files": deleted_files,
        "interactive_hits": interactive_hits,
        "red_flags": red_flags,
        "oversized_files": oversized_files,
        "hints": hints,
    }


def render_text(report: dict, top_n: int = 15) -> str:
    c = report["counts"]
    ext_str = ", ".join(f"{k}({v})" for k, v in list(report["extensions"].items())[:8]) or "none"
    lines = [
        f"# Kratos Verify Scope (`{report['base']}..{report['head']}`)",
        (
            f"- Scope: {c['total_files']} file(s) ({c['non_test']} non-test | {c['tests']} test | "
            f"{c['deleted']} deleted) | extensions: {ext_str}"
        ),
    ]
    if report["red_flags"]:
        lines.append(
            f"- **STATUS: ATTENTION (exit 2 — {c['red_flags']} red flag(s); NOT a crash, verify before Pass)**"
        )
        for rf in report["red_flags"][:top_n]:
            lines.append(f"  - [{rf['type']}] {rf['detail']}")
        if len(report["red_flags"]) > top_n:
            lines.append(f"  - ... +{len(report['red_flags']) - top_n} more (use `--json`)")
    else:
        lines.append("- **STATUS: CLEAN (exit 0 — no guard hits or assertion drops)**")

    if report["deleted_files"]:
        lines.append(f"- Deleted files ({c['deleted']}):")
        for df in report["deleted_files"][:top_n]:
            lines.append(f"  - `{df}`")

    if report["non_test_files"]:
        label = "Non-test changed files" if report["test_files"] else "Changed files"
        lines.append(f"- {label} ({len(report['non_test_files'])}):")
        by_rel = {f["file"]: f for f in report["files"]}
        for nf in report["non_test_files"][:top_n]:
            meta = by_rel[nf]
            lines.append(f"  - [{meta['status']}] `{nf}` (+{meta['added']}/-{meta['deleted']}, {meta['lines']}L)")
        if len(report["non_test_files"]) > top_n:
            lines.append(f"  - ... +{len(report['non_test_files']) - top_n} more (use `--json`)")

    if report["test_files"]:
        lines.append(f"- Matched test files ({c['tests']}):")
        for tf in report["test_files"][:top_n]:
            lines.append(f"  - `{tf}`")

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
        "  0  CLEAN (no --guard hits or --assert net drops, or --no-fail set)\n"
        "  2  ATTENTION (guard hit or assertion drop — NOT a script crash; inspect & verify)\n"
        "  1  ERROR (invalid args, invalid regex, missing git/repo, or unreachable --base/--head)\n\n"
        "Examples:\n"
        "  python verify_scope.py --repo . --base <sha>\n"
        "  python verify_scope.py --repo . --base <sha> --test-glob \"tests/*\" --interactive \"@click\" --guard \"#[ignore]\" --assert \"expect(\""
    )
    ap = KratosArgParser(
        description="Kratos zero-wordlist, self-guiding Git diff scope & verification radar",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    ap.add_argument("--base", default="", help="Base commit SHA/ref (default: HEAD~1)")
    ap.add_argument("--head", default="HEAD", help="Head commit SHA/ref (default: HEAD)")
    ap.add_argument("--worktree", action="store_true", help="Diff HEAD against current working tree")
    ap.add_argument("--test-glob", action="append", default=[], help="Glob matching test paths (repeatable)")
    ap.add_argument("--ignore-glob", action="append", default=[], help="Glob to exclude from scope (repeatable)")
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
        help="Assertion pattern counted in --test-glob files; net drop triggers exit 2 (literal or re:...; repeatable)",
    )
    ap.add_argument("--max-lines", type=int, default=800, help="Oversized file threshold (0 disables; default: 800)")
    ap.add_argument("--top", type=int, default=15, help="Max items per section in text mode (default: 15)")
    ap.add_argument("--no-hints", action="store_true", help="Suppress guidance hints when probes are omitted")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")
    ap.add_argument("--no-fail", action="store_true", help="Always exit 0 even when ATTENTION fires")
    args = ap.parse_args()

    try:
        interactive_m = [Matcher(p, "--interactive") for p in args.interactive]
        guard_m = [Matcher(p, "--guard") for p in args.guard]
        assert_m = [Matcher(p, "--assert") for p in args.assert_pats]
        base_sha, head_sha = resolve_refs(Path(args.repo), args.base, args.head, args.worktree)
        report = analyze(
            repo=Path(args.repo),
            base=base_sha,
            head=head_sha,
            worktree=args.worktree,
            test_globs=args.test_glob,
            ignore_globs=args.ignore_glob,
            interactive_matchers=interactive_m,
            guard_matchers=guard_m,
            assert_matchers=assert_m,
            max_lines=args.max_lines,
            no_hints=args.no_hints,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[verify_scope] error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_text(report, top_n=max(1, args.top)))
    return 0 if (args.no_fail or not report["red_flags"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
