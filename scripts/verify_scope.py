#!/usr/bin/env python3
"""Kratos Verify Scope: language-agnostic Git diff scope, interactive surface & anti-cheat radar.

Pure Python stdlib (zero external deps). Compresses `<base>..<head>` facts for E2A verifiers & humans:
  - Source vs test scope map (flags non-trivial changed source files with 0 matching test changes)
  - Interactive surface delta (added/changed UI event handlers & CLI subcommands with file:line)
  - Assertion-tampering & skipped-test radar (exit 2 ATTENTION on new skips or net assertion drops)
  - New unfinished stub markers (`todo!()`, `unimplemented!()`, `NotImplementedError`, `FIXME:`)
  - Informational oversized changed source files (>800 lines)

Exit codes:
  0 = CLEAN (no mechanical red flags, or --no-fail set)
  2 = ATTENTION (skipped tests added, net assertion drop, or new stubs; NOT a script crash)
  1 = ERROR (invalid args, missing git/repo, or unreachable --base/--head)
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
OVERSIZED_LINE_THRESHOLD = 800

SOURCE_EXTS = frozenset(
    {
        ".rs", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte",
        ".py", ".go", ".java", ".kt", ".kts", ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp",
        ".cs", ".swift", ".lua", ".luau", ".rb", ".php", ".dart", ".zig",
        ".slang", ".hlsl", ".glsl", ".wgsl",
    }
)
TRIVIAL_BASENAMES = frozenset(
    {
        "mod.rs", "lib.rs", "index.ts", "index.js", "index.tsx", "index.mjs",
        "types.ts", "constants.ts", "__init__.py",
    }
)
TEST_DIR_SEGMENTS = frozenset({"test", "tests", "__tests__", "spec", "specs"})
TEST_NAME_RE = re.compile(
    r"(?:^test_|\.(?:test|spec)\.[^.]+$|_(?:test|tests|spec)\.[^.]+$)", re.IGNORECASE
)
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

INLINE_TEST_RE = re.compile(
    r"(?:#\[(?:tokio::)?test\]|\bdef\s+test_\w+|\b(?:it|test)\s*\(\s*['\"])"
)
INTERACTIVE_RE = re.compile(
    r"(?:"
    r"@(?:click|submit|change|input|keydown|keyup)\b"
    r"|v-on:(?:click|submit|change)\b"
    r"|on:(?:click|submit|change)\b"
    r"|\((?:click|submit|change)\)\s*="
    r"|\b(?:onClick|onSubmit|onChange|onKeyDown)\s*="
    r"|addEventListener\s*\(\s*['\"](?:click|submit|change|keydown)['\"]"
    r"|\.add_parser\s*\("
    r"|\.add_subcommand\s*\("
    r"|#\[command\s*\("
    r"|\.command\s*\(\s*['\"]"
    r"|@click\.command\b"
    r")"
)
SKIP_RE = re.compile(
    r"(?:"
    r"#\[ignore(?:\s*=|\s*\])"
    r"|\b(?:it|test|describe)\.skip\s*\("
    r"|\b(?:xit|xtest|xdescribe)\s*\("
    r"|@pytest\.mark\.skip\b"
    r"|@unittest\.skip\b"
    r"|\bt\.Skip(?:f)?\s*\("
    r"|@(?:Disabled|Ignore)\b"
    r")"
)
ASSERT_RE = re.compile(
    r"(?:"
    r"\bassert(?:_eq|_ne)?!\s*\("
    r"|\bassert\b"
    r"|\bexpect\s*\("
    r"|\bself\.assert\w*\s*\("
    r"|pytest\.raises\b"
    r"|#\[should_panic"
    r"|\b(?:require|assert)\.\w+\s*\("
    r")"
)
STUB_RE = re.compile(
    r"(?:"
    r"\b(?:todo|unimplemented)!\s*\("
    r"|\braise\s+NotImplementedError\b"
    r"|(?:^|\s)(?://|#|/\*)\s*FIXME\s*[:(]"
    r")"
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


def is_test_path(rel: str) -> bool:
    parts = [p.lower() for p in Path(rel).parts]
    if any(seg in TEST_DIR_SEGMENTS for seg in parts[:-1]):
        return True
    return bool(TEST_NAME_RE.search(parts[-1]))


def is_source_path(rel: str) -> bool:
    return Path(rel).suffix.lower() in SOURCE_EXTS


def is_trivial_source(rel: str) -> bool:
    name = Path(rel).name.lower()
    return name in TRIVIAL_BASENAMES or name.endswith(".d.ts")


def module_stem(rel: str) -> str:
    stem = Path(rel).stem.lower()
    stem = re.sub(r"^(?:use|get|set)", "", stem) or stem
    return stem


def parse_diff(repo: Path, base: str, head: str, worktree: bool) -> dict:
    diff_range = [base] if worktree else [f"{base}..{head}"]
    ns_proc = run_git(repo, ["diff", "--name-status", "--no-renames", *diff_range])
    if ns_proc.returncode != 0:
        raise RuntimeError(f"git diff --name-status failed: {ns_proc.stderr.strip()}")

    changed_status: dict[str, str] = {}
    for ln in ns_proc.stdout.splitlines():
        cols = ln.split("\t", 1)
        if len(cols) == 2:
            changed_status[cols[1].replace("\\", "/")] = cols[0].strip()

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
            cur_file = raw[6:].replace("\\", "/")
            added_by_file.setdefault(cur_file, [])
            removed_by_file.setdefault(cur_file, [])
            continue
        if raw.startswith("+++ /dev/null"):
            # Keep deleted test files active so removed assertions are still audited
            if old_file and is_test_path(old_file):
                cur_file = old_file
                removed_by_file.setdefault(cur_file, [])
            else:
                cur_file = ""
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

    source_files: list[str] = []
    test_files: list[str] = []
    doc_config_files: list[str] = []

    for rel, st in sorted(changed_status.items()):
        if is_test_path(rel):
            test_files.append(rel)
        elif is_source_path(rel):
            if st != "D":
                source_files.append(rel)
        else:
            doc_config_files.append(rel)

    test_added_blob = "\n".join(
        text for tf in test_files for _, text in added_by_file.get(tf, [])
    ).lower()
    test_names_lower = [Path(tf).name.lower() for tf in test_files]

    untested_source: list[str] = []
    interactive_handlers: list[dict] = []
    red_flags: list[dict] = []
    oversized_files: list[dict] = []

    for sf in source_files:
        added_lines = added_by_file.get(sf, [])
        has_inline_test = any(INLINE_TEST_RE.search(txt) for _, txt in added_lines)

        if not is_trivial_source(sf) and not has_inline_test:
            stem = module_stem(sf)
            stem_matched = len(stem) >= 3 and (
                any(stem in tn for tn in test_names_lower) or stem in test_added_blob
            )
            if not stem_matched:
                untested_source.append(sf)

        for lno, txt in added_lines:
            if INTERACTIVE_RE.search(txt):
                interactive_handlers.append(
                    {"file": sf, "line": lno, "snippet": txt.strip()[:100]}
                )
            if SKIP_RE.search(txt):
                red_flags.append(
                    {
                        "type": "SKIP_ADDED",
                        "file": sf,
                        "line": lno,
                        "detail": f"`{sf}:{lno}` added inline test skip/ignore marker: {txt.strip()[:90]}",
                    }
                )
            if STUB_RE.search(txt):
                red_flags.append(
                    {
                        "type": "NEW_STUB",
                        "file": sf,
                        "line": lno,
                        "detail": f"`{sf}:{lno}` added stub marker: {txt.strip()[:90]}",
                    }
                )

        fp = repo / sf
        if fp.is_file():
            try:
                line_count = sum(1 for _ in fp.open("r", encoding="utf-8", errors="replace"))
            except OSError:
                line_count = 0
            if line_count > OVERSIZED_LINE_THRESHOLD:
                oversized_files.append({"file": sf, "lines": line_count})

    for tf in test_files:
        added_lines = added_by_file.get(tf, [])
        removed_lines = removed_by_file.get(tf, [])
        for lno, txt in added_lines:
            if SKIP_RE.search(txt):
                red_flags.append(
                    {
                        "type": "SKIP_ADDED",
                        "file": tf,
                        "line": lno,
                        "detail": f"`{tf}:{lno}` added skip/ignore marker: {txt.strip()[:90]}",
                    }
                )
        add_asserts = sum(1 for _, txt in added_lines if ASSERT_RE.search(txt))
        rem_asserts = sum(1 for txt in removed_lines if ASSERT_RE.search(txt))
        if rem_asserts > add_asserts:
            red_flags.append(
                {
                    "type": "ASSERTION_DROP",
                    "file": tf,
                    "line": None,
                    "detail": (
                        f"`{tf}` net assertion drop (-{rem_asserts} / +{add_asserts} assertion lines)"
                    ),
                }
            )

    oversized_files.sort(key=lambda x: -x["lines"])
    status = "ATTENTION" if red_flags else "CLEAN"
    return {
        "repo": str(repo.resolve()),
        "base": base,
        "head": head,
        "status": status,
        "counts": {
            "source": len(source_files),
            "tests": len(test_files),
            "docs_config": len(doc_config_files),
            "untested_source": len(untested_source),
            "interactive_handlers": len(interactive_handlers),
            "red_flags": len(red_flags),
        },
        "source_files": source_files,
        "test_files": test_files,
        "untested_source_files": untested_source,
        "interactive_handlers": interactive_handlers,
        "red_flags": red_flags,
        "oversized_files": oversized_files,
    }


def render_text(report: dict, top_n: int = 15) -> str:
    c = report["counts"]
    lines = [
        f"# Kratos Verify Scope (`{report['base']}..{report['head']}`)",
        (
            f"- Scope: {c['source']} source | {c['tests']} test | {c['docs_config']} doc/config file(s) "
            f"| {c['interactive_handlers']} interactive handler(s) touched"
        ),
    ]
    if report["red_flags"]:
        lines.append(
            f"- **STATUS: ATTENTION (exit 2 — {c['red_flags']} mechanical red flag(s); NOT a crash, verify before Pass)**"
        )
        for rf in report["red_flags"][:top_n]:
            lines.append(f"  - [{rf['type']}] {rf['detail']}")
        if len(report["red_flags"]) > top_n:
            lines.append(f"  - ... +{len(report['red_flags']) - top_n} more (use `--json`)")
    else:
        lines.append("- **STATUS: CLEAN (exit 0 — no assertion drop, skip marker, or new stub detected)**")

    if report["untested_source_files"]:
        lines.append(
            f"- Non-trivial source files without matching test diff ({c['untested_source']} — E2A verify coverage):"
        )
        for sf in report["untested_source_files"][:top_n]:
            lines.append(f"  - `{sf}`")
        if len(report["untested_source_files"]) > top_n:
            lines.append(f"  - ... +{len(report['untested_source_files']) - top_n} more (use `--json`)")

    if report["interactive_handlers"]:
        by_file = len({h["file"] for h in report["interactive_handlers"]})
        lines.append(
            f"- Interactive surface touched ({c['interactive_handlers']} handler(s) across {by_file} file(s) — must match real E2A run):"
        )
        for h in report["interactive_handlers"][:top_n]:
            lines.append(f"  - `{h['file']}:{h['line']}` -> `{h['snippet']}`")
        if len(report["interactive_handlers"]) > top_n:
            lines.append(f"  - ... +{len(report['interactive_handlers']) - top_n} more (use `--json`)")

    if report["oversized_files"]:
        lines.append(f"- Oversized changed source files (>{OVERSIZED_LINE_THRESHOLD} lines):")
        for o in report["oversized_files"][:top_n]:
            lines.append(f"  - `{o['file']}` ({o['lines']} lines)")

    return "\n".join(lines)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    epilog = (
        "Exit codes:\n"
        "  0  CLEAN (no mechanical red flags, or --no-fail set)\n"
        "  2  ATTENTION (added skip markers, net assertion drops, or new stubs — NOT a crash)\n"
        "  1  ERROR (invalid args, missing git/repo, or unreachable --base/--head)\n\n"
        "Example:\n"
        "  python verify_scope.py --repo . --base <prev_checkpoint_or_track_base>"
    )
    ap = KratosArgParser(
        description="Kratos mechanical diff scope, interactive surface & anti-cheat radar",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    ap.add_argument("--base", default="", help="Base commit SHA/ref (default: HEAD~1)")
    ap.add_argument("--head", default="HEAD", help="Head commit SHA/ref (default: HEAD)")
    ap.add_argument(
        "--worktree",
        action="store_true",
        help="Diff HEAD against current working tree instead of commit range",
    )
    ap.add_argument("--top", type=int, default=15, help="Max items per section in text mode (default: 15)")
    ap.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")
    ap.add_argument("--no-fail", action="store_true", help="Always exit 0 even when ATTENTION fires")
    args = ap.parse_args()

    try:
        base_sha, head_sha = resolve_refs(Path(args.repo), args.base, args.head, args.worktree)
        report = parse_diff(Path(args.repo), base_sha, head_sha, args.worktree)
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
