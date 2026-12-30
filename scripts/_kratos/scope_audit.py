"""Diff collection, text probes, guidance hints, and live/inflight state checks for `verify_scope`."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re

from locked_tests import get_hidden_index_flags

from .git_core import run_git, split_lf_lines
from .scope_probes import (
    Matcher,
    count_assertions,
    count_lines_from_commit,
    is_plain_text_blob,
    matches_any_glob,
    strip_comments_from_line,
)

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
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


def collect_diff_and_untracked(
    repo: Path,
    base_sha: str,
    head_sha: str,
    worktree: bool,
    ignore_globs: list[str],
    *,
    ignore_work_untracked: bool = True,
) -> tuple[
    dict[str, str],
    int,
    dict[str, tuple[int, int, bool]],
    dict[str, list[tuple[int, str]]],
    dict[str, list[str]],
    dict[str, int],
]:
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
                pass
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
            cur_file = old_file if old_file in status_by_file else ""
            if cur_file:
                removed_by_file.setdefault(cur_file, [])
            continue
        m = HUNK_RE.match(raw)
        if m:
            rem_old = int(m.group(2)) if m.group(2) is not None else 1
            new_line = int(m.group(3))
            rem_new = int(m.group(4)) if m.group(4) is not None else 1

    if worktree:
        # Also merge staged (`--cached`) changes so index-only edits/deletions reverted on disk cannot hide.
        c_ns = run_git(repo, [*DIFF_BASE_ARGS, "--cached", "--name-status", base_sha])
        c_staged_files: dict[str, str] = {}
        if c_ns.returncode == 0:
            for ln in split_lf_lines(c_ns.stdout):
                parts = ln.split("\t", 1)
                if len(parts) != 2:
                    continue
                st_c = parts[0][:1]
                rel_c = parts[1].replace("\\", "/")
                if matches_any_glob(rel_c, ignore_globs):
                    if rel_c not in status_by_file:
                        ignored_count += 1
                    continue
                c_staged_files[rel_c] = st_c
                if rel_c not in status_by_file:
                    status_by_file[rel_c] = st_c
        if c_staged_files:
            c_num = run_git(repo, [*DIFF_BASE_ARGS, "--cached", "--numstat", base_sha])
            if c_num.returncode == 0:
                for ln in split_lf_lines(c_num.stdout):
                    parts = ln.split("\t", 2)
                    if len(parts) != 3:
                        continue
                    a_s, d_s, rel_c = parts[0], parts[1], parts[2].replace("\\", "/")
                    if rel_c in c_staged_files and rel_c not in numstat:
                        is_bin = a_s == "-" and d_s == "-"
                        numstat[rel_c] = (0 if is_bin else int(a_s), 0 if is_bin else int(d_s), is_bin)
            c_uni = run_git(repo, [*DIFF_BASE_ARGS, "--cached", "-U0", base_sha])
            if c_uni.returncode == 0:
                c_cur = ""
                c_old = ""
                c_new_ln = 0
                c_rem_old = 0
                c_rem_new = 0
                for raw in split_lf_lines(c_uni.stdout):
                    if c_rem_old > 0 or c_rem_new > 0:
                        if raw.startswith("+"):
                            if c_cur:
                                pair = (c_new_ln, raw[1:])
                                existing = added_by_file.setdefault(c_cur, [])
                                if pair not in existing:
                                    existing.append(pair)
                            c_new_ln += 1
                            c_rem_new = max(0, c_rem_new - 1)
                        elif raw.startswith("-"):
                            if c_cur:
                                removed_by_file.setdefault(c_cur, []).append(raw[1:])
                            c_rem_old = max(0, c_rem_old - 1)
                        elif raw.startswith(" ") or raw == "":
                            c_new_ln += 1
                            c_rem_old = max(0, c_rem_old - 1)
                            c_rem_new = max(0, c_rem_new - 1)
                        continue
                    if raw.startswith("diff --git "):
                        c_cur = ""
                        c_old = ""
                    elif raw.startswith("--- a/"):
                        cand = raw[6:].replace("\\", "/")
                        c_old = cand if cand in c_staged_files else cand.rstrip("\t")
                    elif raw.startswith("--- /dev/null"):
                        c_old = ""
                    elif raw.startswith("+++ b/"):
                        cand = raw[6:].replace("\\", "/")
                        rel_c = cand if cand in c_staged_files else cand.rstrip("\t")
                        c_cur = rel_c if rel_c in c_staged_files else ""
                    elif raw.startswith("+++ /dev/null"):
                        c_cur = c_old if c_old in c_staged_files else ""
                    else:
                        mc = HUNK_RE.match(raw)
                        if mc:
                            c_rem_old = int(mc.group(2)) if mc.group(2) is not None else 1
                            c_new_ln = int(mc.group(3))
                            c_rem_new = int(mc.group(4)) if mc.group(4) is not None else 1

        ls_proc = run_git(repo, ["ls-files", "--others", "--exclude-standard"])
        if ls_proc.returncode == 0:
            for ln in split_lf_lines(ls_proc.stdout):
                rel = ln.replace("\\", "/")
                if not rel or rel in status_by_file:
                    continue
                if ignore_work_untracked and (rel == ".work" or rel.startswith(".work/")):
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

    return status_by_file, ignored_count, numstat, added_by_file, removed_by_file, line_counts


def run_text_probes(
    repo: Path,
    base_sha: str,
    head_sha: str,
    worktree: bool,
    status_by_file: dict[str, str],
    numstat: dict[str, tuple[int, int, bool]],
    added_by_file: dict[str, list[tuple[int, str]]],
    removed_by_file: dict[str, list[str]],
    test_files: list[str],
    non_test_files: list[str],
    interactive_matchers: list[Matcher],
    guard_matchers: list[Matcher],
    assert_matchers: list[Matcher],
) -> tuple[list[dict], list[dict], int, int, int]:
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
                head_is_text = st != "D" and is_plain_text_blob(repo, head_sha, tf, worktree=worktree)
                base_is_text = st not in ("A", "?") and is_plain_text_blob(repo, base_sha, tf)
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
            if any(strip_comments_from_line(ln).strip() for ln in added_lines) or any(
                strip_comments_from_line(ln).strip() for ln in removed_lines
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
            if is_plain_text_blob(repo, head_sha, rel, worktree=worktree):
                red_flags.append(
                    {
                        "type": "MASKED_TEXT_FILE",
                        "file": rel,
                        "line": None,
                        "detail": f"`{rel}` is plain text but git emitted a binary/no-diff patch (check `.gitattributes`)",
                    }
                )

    return interactive_hits, red_flags, audited_text_test_files, total_assert_added, total_assert_removed


def build_hints(
    *,
    no_hints: bool,
    status_by_file: dict[str, str],
    ignored_count: int,
    ext_counts: Counter[str],
    test_globs: list[str],
    test_files: list[str],
    interactive_matchers: list[Matcher],
    guard_matchers: list[Matcher],
    assert_matchers: list[Matcher],
) -> list[str]:
    hints: list[str] = []
    if no_hints:
        return hints
    if status_by_file:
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
    elif ignored_count > 0:
        hints.append(
            f"All {ignored_count} changed file(s) were excluded by `--ignore-glob`; 0 files audited (NOT CLEAN)."
        )
    return hints


def audit_live_and_inflight_state(
    repo: Path,
    base_sha: str,
    head_sha: str,
    worktree: bool,
    *,
    ignore_inflight_markers: set[str] | None,
    ignore_work_untracked: bool,
) -> tuple[bool, list[dict]]:
    flags: list[dict] = []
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
                flags.append(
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
            flags.append(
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
                flags.append(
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
    return auditing_live, flags
