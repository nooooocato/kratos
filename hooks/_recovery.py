#!/usr/bin/env python3
"""Private recovery, hazard probe, and manual /compact piggyback helpers for Kratos hooks.

Pure stdlib (`python -B -S` safe). Loaded exclusively by `hooks/_odometer.py` via
`importlib.util.spec_from_file_location` (immune to untrusted CWD/PYTHONPATH hijacking).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile

_TAIL_CHUNK = 65536
_USER_TAIL_MAX_SCAN = 2 * 1024 * 1024
_FULL_CP_MAX_SCAN = 16 * 1024 * 1024
_MAX_LINE_BYTES = 16 * 1024 * 1024
_FRESH_CP_MAX_TURNS = 12
_ROOT_THRESHOLDS_K: tuple[int, int] = (250, 380)

_MAX_SWARM_TRACKED = 64
_MAX_INTEGRATOR_DIR_SCAN = 4096
_MAX_INTEGRATOR_STATS = 64
_INTEGRATOR_SENTINELS = ("wave-inflight.json", "red-inflight.json", "preflight-inflight.json")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,128}$")
_SWARM_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
_RESERVED_SWARM_NAMES = frozenset({"all", "coordinator"})

_USER_REQUEST_HEAD_RE = re.compile(
    r"^<USER_REQUEST>\s*(.*?)(?:\s*</USER_REQUEST>|$)", re.DOTALL | re.IGNORECASE
)
_COMPACT_WITH_TEXT_RE = re.compile(r"^/compact\s+\S", re.IGNORECASE)
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE_OPEN_RE = re.compile(r"^([`~]{3,})")
_SUMMARY_OPEN_RE = re.compile(r"<summary\b[^>]*>", re.IGNORECASE)
_ACTIONABLE_HEADING_RE = re.compile(
    r"\b(?:next\s+steps?|action(?:\s+items?)?|todo|pending|remaining|resume|immediate|"
    r"current\s+state|work\s+in\s+progress|left\s+to\s+be\s+done|needs?\s+to\s+be\s+done)\b",
    re.IGNORECASE,
)
_EXCLUDED_SECTION_RE = re.compile(
    r"\b(?:user\s+requests?|completed(?:\s+work|\s+tasks?)?|work\s+completed|progress|"
    r"history|previous\s+(?:work|turns?|steps?)|prior\s+(?:work|turns?|steps?)|"
    r"accomplished|already\s+done)\b",
    re.IGNORECASE,
)
_TRUNC_MARKER_RE = re.compile(r"<truncated\s+\d+\s+bytes>", re.IGNORECASE)
_COOCCUR_BEFORE = 600
_COOCCUR_AFTER = 1600
_INTERVENING_MAX_SCAN = 4 * 1024 * 1024


def _is_reparse(st: os.stat_result) -> bool:
    return bool(getattr(st, "st_reparse_tag", 0))


def _is_regular_nonlink(path: str) -> bool:
    try:
        st = os.lstat(path)
        return stat.S_ISREG(st.st_mode) and not _is_reparse(st)
    except OSError:
        return False


def _is_real_dir(path: str) -> bool:
    try:
        st = os.lstat(path)
        return stat.S_ISDIR(st.st_mode) and not _is_reparse(st)
    except OSError:
        return False


def _entry_is_regular_nonlink(entry: os.DirEntry[str]) -> bool:
    try:
        if not entry.is_file(follow_symlinks=False):
            return False
        return not _is_reparse(entry.stat(follow_symlinks=False))
    except OSError:
        return False


def _valid_parent_dir(parent: str, *, allow_missing: bool = False) -> bool:
    if not parent:
        return True
    if os.path.basename(parent) == "scratch":
        art_dir = os.path.dirname(parent)
        if art_dir and (os.path.lexists(art_dir) or not allow_missing) and not _is_real_dir(art_dir):
            return False
    return _is_real_dir(parent) if os.path.lexists(parent) else allow_missing


def _session_state_key(payload: dict) -> str:
    raw_cid = str(payload.get("conversationId") or "").strip()
    if raw_cid:
        return raw_cid
    tp = payload.get("transcriptPath")
    if isinstance(tp, str) and tp.strip():
        return f"tp:{os.path.normcase(os.path.abspath(tp.strip()))}"
    return ""


def _swarm_dir_path(payload: dict, state_key: str) -> str:
    digest = hashlib.sha256(state_key.encode("utf-8", "replace")).hexdigest()[:16]
    art_dir = payload.get("artifactDirectoryPath")
    if isinstance(art_dir, str) and art_dir.strip():
        return os.path.join(art_dir.strip(), "scratch", f".kratos_swarm_{digest}")
    return os.path.join(tempfile.gettempdir(), f"kratos-swarm-{digest}")


def update_swarm_workers(payload: dict, action: str, args: dict) -> None:
    """Lock-free, junction/symlink-safe per-worker sentinel tracking for `/swarm`."""
    state_key = _session_state_key(payload)
    base_name = str(args.get("name") or "").strip().lower()
    if not state_key or not base_name:
        return
    sdir = _swarm_dir_path(payload, state_key)
    parent = os.path.dirname(sdir)

    if action == "add":
        if (
            not _SWARM_NAME_RE.fullmatch(base_name)
            or base_name in _RESERVED_SWARM_NAMES
            or base_name.startswith("coordinator-")
        ):
            return
        tasks, raw_n = args.get("tasks"), args.get("n")
        if isinstance(tasks, list) and tasks:
            names = [f"{base_name}-{i}" for i in range(1, min(len(tasks), _MAX_SWARM_TRACKED) + 1)]
        elif isinstance(raw_n, int) and not isinstance(raw_n, bool) and raw_n > 1:
            names = [f"{base_name}-{i}" for i in range(1, min(raw_n, _MAX_SWARM_TRACKED) + 1)]
        else:
            names = [base_name]
        valid_names = [nm for nm in names if _SWARM_NAME_RE.fullmatch(nm)]
        if not valid_names:
            return
        try:
            if (parent and not _valid_parent_dir(parent, allow_missing=True)) or (
                os.path.lexists(sdir) and not _is_real_dir(sdir)
            ):
                return
            os.makedirs(sdir, exist_ok=True)
            if (parent and not _valid_parent_dir(parent)) or not _is_real_dir(sdir):
                return
            open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            for nm in valid_names:
                marker = os.path.join(sdir, nm)
                if not os.path.lexists(marker):
                    try:
                        os.close(os.open(marker, open_flags, 0o600))
                    except OSError:
                        continue
        except OSError:
            pass
    elif action == "kill":
        if (parent and not _valid_parent_dir(parent)) or not _is_real_dir(sdir):
            return
        if base_name == "all":
            try:
                with os.scandir(sdir) as it:
                    for idx, entry in enumerate(it):
                        if idx >= _MAX_SWARM_TRACKED * 2:
                            break
                        if _SWARM_NAME_RE.fullmatch(entry.name) and _entry_is_regular_nonlink(entry):
                            try:
                                os.unlink(entry.path)
                            except OSError:
                                continue
            except OSError:
                pass
            return
        if not _SWARM_NAME_RE.fullmatch(base_name):
            return
        shard_re = re.compile(rf"^{re.escape(base_name)}-\d+$")
        try:
            exact = os.path.join(sdir, base_name)
            if _is_regular_nonlink(exact):
                try:
                    os.unlink(exact)
                except OSError:
                    pass
            with os.scandir(sdir) as it:
                for idx, entry in enumerate(it):
                    if idx >= _MAX_SWARM_TRACKED * 2:
                        break
                    if shard_re.fullmatch(entry.name) and _entry_is_regular_nonlink(entry):
                        try:
                            os.unlink(entry.path)
                        except OSError:
                            continue
        except OSError:
            pass


def _list_active_swarm_workers(payload: dict, state_key: str) -> list[str]:
    sdir = _swarm_dir_path(payload, state_key)
    parent = os.path.dirname(sdir)
    if (parent and not _valid_parent_dir(parent)) or not _is_real_dir(sdir):
        return []
    workers: list[str] = []
    try:
        with os.scandir(sdir) as it:
            for idx, entry in enumerate(it):
                if idx >= _MAX_SWARM_TRACKED * 2:
                    break
                if _SWARM_NAME_RE.fullmatch(entry.name) and _entry_is_regular_nonlink(entry):
                    workers.append(entry.name)
    except OSError:
        return []
    workers.sort()
    return workers[:6]


def _probe_work_hazards(ws_root: str | None) -> tuple[bool, list[str]]:
    """Junction/symlink-safe zero-subprocess `.work/` probe returning `(has_digest, integrator)`."""
    if not ws_root:
        return False, []
    work_dir = os.path.join(ws_root, ".work")
    if not _is_real_dir(work_dir):
        return False, []

    has_digest = _is_regular_nonlink(os.path.join(work_dir, "morning-digest.md"))
    integrator_items: list[str] = []
    integ_dir = os.path.join(work_dir, "integrator")
    if _is_real_dir(integ_dir):
        for sentinel in _INTEGRATOR_SENTINELS:
            if _is_regular_nonlink(os.path.join(integ_dir, sentinel)):
                integrator_items.append(sentinel)
        try:
            stat_count = 0
            with os.scandir(integ_dir) as it:
                for idx, entry in enumerate(it):
                    if idx >= _MAX_INTEGRATOR_DIR_SCAN or stat_count >= _MAX_INTEGRATOR_STATS:
                        break
                    name = entry.name
                    if not (name.startswith("red-token-") and name.endswith(".json")):
                        continue
                    stat_count += 1
                    if _entry_is_regular_nonlink(entry):
                        integrator_items.append(name if _SAFE_NAME_RE.fullmatch(name) else "<unsafe-name>")
        except OSError:
            pass
    integrator_items.sort()
    return has_digest, integrator_items[:6]


def is_manual_compact_with_text(raw_text: object, *, allow_wrapper: bool = False) -> bool:
    """Return True iff `raw_text` starts with `/compact` followed by non-whitespace trailing text.

    Only unwraps an anchored leading `<USER_REQUEST>` block when `allow_wrapper=True` (transcript
    `USER_INPUT.content`), tolerating truncated rows missing `</USER_REQUEST>` while rejecting
    embedded `<USER_REQUEST>` snippets inside normal user prompts.
    """
    if not isinstance(raw_text, str):
        return False
    text = raw_text.strip()
    if not text:
        return False
    if allow_wrapper:
        m = _USER_REQUEST_HEAD_RE.match(text)
        if m:
            text = m.group(1).strip()
    return bool(_COMPACT_WITH_TEXT_RE.match(text))


def _iter_tail_lines_reverse(f, size: int, max_scan: int, max_line: int):
    """Yield `(raw_line, line_start)` backwards from EOF within `max_scan` bytes."""
    pos = size
    carry_chunks: list[bytes] = []
    carry_len, carry_end, carry_dropped, scanned = 0, size, False, 0

    while pos > 0 and scanned < max_scan:
        step = min(_TAIL_CHUNK, pos)
        pos -= step
        scanned += step
        f.seek(pos)
        chunk = f.read(step)

        last_nl = chunk.rfind(b"\n")
        if last_nl == -1:
            carry_len += len(chunk)
            if not carry_dropped:
                if carry_len > max_line:
                    carry_chunks.clear()
                    carry_dropped = True
                else:
                    carry_chunks.append(chunk)
            continue

        first_nl = chunk.find(b"\n") if pos > 0 else -1
        tail_part = chunk[last_nl + 1 :]
        if not carry_dropped and (tail_part or carry_chunks):
            if tail_part:
                carry_chunks.append(tail_part)
            tail_line = b"".join(reversed(carry_chunks))
            yield tail_line, carry_end - len(tail_line)

        mid = chunk[first_nl + 1 : last_nl + 1] if pos > 0 else chunk[: last_nl + 1]
        if mid:
            line_end = pos + last_nl + 1
            for raw in reversed(mid.splitlines(keepends=True)):
                line_start = line_end - len(raw)
                line_end = line_start
                yield raw, line_start

        if pos > 0:
            new_carry = chunk[: first_nl + 1]
            carry_chunks, carry_len, carry_end, carry_dropped = [new_carry], len(new_carry), pos + first_nl + 1, False
        else:
            carry_chunks, carry_len, carry_end, carry_dropped = [], 0, 0, False

    if not carry_dropped and carry_chunks:
        leftover = b"".join(reversed(carry_chunks))
        yield leftover, carry_end - len(leftover)


def extract_trailing_compact_user_anchor(transcript_path: str) -> str:
    """Return stable `<offset>:<sha12>` anchor if EOF has a fresh `/compact <text>` `USER_INPUT`.

    Stops immediately upon encountering `PLANNER_RESPONSE` or `CHECKPOINT`, guaranteeing that
    background-task wakeups carrying a stale `lastUserInput` never false-trigger pre-compact.
    """
    if not transcript_path:
        return ""
    try:
        size = os.path.getsize(transcript_path)
        if size <= 0:
            return ""
        with open(transcript_path, "rb") as f:
            for raw, line_start in _iter_tail_lines_reverse(f, size, _USER_TAIL_MAX_SCAN, _USER_TAIL_MAX_SCAN):
                if (
                    b'"USER_INPUT"' not in raw
                    and b'"PLANNER_RESPONSE"' not in raw
                    and b'"CHECKPOINT"' not in raw
                ):
                    continue
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                rtype = row.get("type")
                if rtype in {"PLANNER_RESPONSE", "CHECKPOINT"}:
                    return ""
                if rtype == "USER_INPUT":
                    if is_manual_compact_with_text(row.get("content"), allow_wrapper=True):
                        anchor_off = max(1, line_start + 1)
                        sig = hashlib.sha256(raw.rstrip(b"\r\n")).hexdigest()[:12]
                        return f"{anchor_off}:{sig}"
                    return ""
    except OSError:
        return ""
    return ""


def _is_excluded_heading(title: str) -> bool:
    if _ACTIONABLE_HEADING_RE.search(title):
        return False
    return bool(_EXCLUDED_SECTION_RE.search(title))


def _actionable_summary_text(content: str) -> str:
    """Strip `# User Requests` and completed/historical sections (tracking heading depth, fences, and `<summary>`)."""
    kept: list[str] = []
    skip_level: int | None = None
    fence_char = ""
    fence_len = 0

    for line in content.splitlines():
        stripped = line.strip()
        if fence_char:
            if (
                stripped.startswith(fence_char * fence_len)
                and stripped.strip(fence_char) == ""
            ):
                fence_char, fence_len = "", 0
            if skip_level is None:
                kept.append(line)
            continue

        fm = _FENCE_OPEN_RE.match(stripped)
        if fm:
            # Ignore single-line inline ```code``` (matching closing run on same line).
            tok = fm.group(1)
            rest = stripped[len(tok) :]
            if tok not in rest:
                fence_char, fence_len = tok[0], len(tok)
            if skip_level is None:
                kept.append(line)
            continue

        if _SUMMARY_OPEN_RE.search(stripped):
            skip_level = None
            kept.append(line)
            continue

        hm = _MD_HEADING_RE.match(stripped)
        if hm:
            level = len(hm.group(1))
            title = hm.group(2)
            if skip_level is not None:
                if level > skip_level:
                    continue
                skip_level = None
            if _is_excluded_heading(title):
                skip_level = level
                continue
            kept.append(line)
            continue

        if skip_level is None:
            kept.append(line)
    return "\n".join(kept)


def _summary_has_required_markers(content: str, *, require_swarm: bool, require_digest: bool) -> bool:
    actionable = _actionable_summary_text(content).lower()
    if "kratos-recovery" not in actionable:
        return False
    start = 0
    while True:
        pos = actionable.find("kratos-recovery", start)
        if pos == -1:
            return False
        win = actionable[max(0, pos - _COOCCUR_BEFORE) : pos + _COOCCUR_AFTER]
        base_ok = (
            "protocol.md" in win
            and "tracks.md" in win
            and "active.md" in win
            and "git status" in win
        )
        swarm_ok = (not require_swarm) or ("read_board" in win and "swarm" in win)
        digest_ok = (not require_digest) or ("morning-digest.md" in win)
        if base_ok and swarm_ok and digest_ok:
            return True
        start = pos + 15


def _compact_matches_full_content(compact_content: str, full_content: str) -> bool:
    """Verify truncated compact `CHECKPOINT` prefix/suffix correlates with candidate `full_content`."""
    m = _TRUNC_MARKER_RE.search(compact_content)
    if m:
        pre = compact_content[: m.start()].rstrip("\r\n")
        suf = compact_content[m.end() :].lstrip("\r\n")
        pre_probe = pre[:128]
        suf_probe = suf[-128:]
        if not pre_probe and not suf_probe:
            return False
        if pre_probe and not full_content.startswith(pre_probe):
            return False
        if suf_probe and not full_content.endswith(suf_probe):
            return False
        return True
    probe = compact_content[:128]
    return bool(probe) and full_content.startswith(probe)


def has_intervening_turn_before_cp(transcript_path: str, pre_anchor: str, cp_off: int) -> bool:
    """Return True if a real `PLANNER_RESPONSE` or newer `USER_INPUT` intervened between `pre_anchor` and `cp_off`.

    Verifies exact line-start boundary and `sha12` digest of the armed `USER_INPUT` line and fails
    closed (returns True) on rewritten offsets, hash mismatch, oversized gaps, or I/O errors.
    """
    if not transcript_path or not pre_anchor or ":" not in pre_anchor:
        return True
    head, armed_sig = pre_anchor.split(":", 1)
    if not head.isdigit() or not armed_sig:
        return True
    armed_off = int(head)
    if armed_off <= 0 or cp_off <= armed_off or (cp_off - armed_off) > _INTERVENING_MAX_SCAN:
        return True
    try:
        with open(transcript_path, "rb") as f:
            if armed_off > 1:
                f.seek(armed_off - 2)
                if f.read(1) != b"\n":
                    return True
            else:
                f.seek(0)
            user_line = f.readline(_INTERVENING_MAX_SCAN)
            if not user_line or not user_line.endswith(b"\n"):
                return True
            if hashlib.sha256(user_line.rstrip(b"\r\n")).hexdigest()[:12] != armed_sig:
                return True
            limit = cp_off - 1
            if f.tell() > limit:
                return True
            while f.tell() < limit:
                remaining = limit - f.tell()
                raw = f.readline(min(remaining, _INTERVENING_MAX_SCAN))
                if not raw:
                    break
                if b'"USER_INPUT"' not in raw and b'"PLANNER_RESPONSE"' not in raw:
                    continue
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                rtype = row.get("type")
                if rtype == "USER_INPUT":
                    return True
                if rtype == "PLANNER_RESPONSE":
                    in_tok = row.get("input_tokens")
                    cr_tok = row.get("cache_read_tokens")
                    in_v = in_tok if isinstance(in_tok, int) and not isinstance(in_tok, bool) and in_tok > 0 else 0
                    cr_v = cr_tok if isinstance(cr_tok, int) and not isinstance(cr_tok, bool) and cr_tok > 0 else 0
                    if in_v + cr_v > 0:
                        return True
        return False
    except OSError:
        return True


def checkpoint_preserved_recovery(
    transcript_path: str,
    cp_raw: bytes,
    cp_step_index: int | None,
    *,
    require_swarm: bool,
    require_digest: bool,
) -> bool:
    """Verify whether the new `CHECKPOINT` preserved `[kratos-recovery]`.

    Truncated compact `CHECKPOINT`s are NEVER trusted directly (middle truncation can swallow an
    enclosing excluded heading); they require strict correlated verification against sibling
    `transcript_full.jsonl` and fail closed to `False` if unavailable or mismatched.
    """
    if not cp_raw:
        return False
    try:
        row = json.loads(cp_raw)
    except ValueError:
        return False
    if not isinstance(row, dict) or row.get("type") != "CHECKPOINT":
        return False
    content = row.get("content")
    if not isinstance(content, str):
        return False

    is_truncated = bool(row.get("truncated_fields")) or bool(_TRUNC_MARKER_RE.search(content))
    if not is_truncated:
        return _summary_has_required_markers(
            content, require_swarm=require_swarm, require_digest=require_digest
        )
    if not transcript_path or cp_step_index is None:
        return False

    parent = os.path.dirname(transcript_path)
    if not parent or os.path.basename(transcript_path).lower() == "transcript_full.jsonl":
        return False
    full_path = os.path.join(parent, "transcript_full.jsonl")
    if not _valid_parent_dir(parent) or not _is_regular_nonlink(full_path):
        return False

    try:
        st = os.lstat(full_path)
        if not stat.S_ISREG(st.st_mode) or _is_reparse(st) or st.st_size <= 0:
            return False
        fd = os.open(full_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as f:
            seen_planners = 0
            for raw, _ in _iter_tail_lines_reverse(f, st.st_size, _FULL_CP_MAX_SCAN, _MAX_LINE_BYTES):
                if b'"CHECKPOINT"' not in raw and b'"PLANNER_RESPONSE"' not in raw:
                    continue
                try:
                    full_row = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(full_row, dict):
                    continue
                rtype = full_row.get("type")
                if rtype == "PLANNER_RESPONSE":
                    seen_planners += 1
                    if seen_planners > _FRESH_CP_MAX_TURNS + 2:
                        return False
                    continue
                if rtype == "CHECKPOINT":
                    full_step = full_row.get("step_index")
                    if not isinstance(full_step, int) or isinstance(full_step, bool):
                        continue
                    if full_step > cp_step_index:
                        continue
                    if full_step < cp_step_index:
                        return False
                    full_content = full_row.get("content")
                    if not isinstance(full_content, str):
                        return False
                    if not _compact_matches_full_content(content, full_content):
                        return False
                    return _summary_has_required_markers(
                        full_content, require_swarm=require_swarm, require_digest=require_digest
                    )
    except OSError:
        return False
    return False


def _make_system_step(sys_msg: str, user_md: str) -> dict:
    return {"systemMessage": {"systemMessage": sys_msg, "metadata": {"user_markdown": user_md}}}


def _root_odometer_messages(level: str, approx_k: int) -> tuple[str, str]:
    root_sys = (
        f"[kratos-odometer] Telemetry (user UI notified): Root ~{approx_k}K tokens. "
        "Continue normally; [kratos-recovery] handles compaction."
    )
    if level == "strong":
        root_md = (
            f"📊 **Kratos Context (~{approx_k}K)**: High context window; automation continues "
            "uninterrupted and will auto-recover after compaction via `[kratos-recovery]`. "
            "Run `/compact` or switch to a fresh window whenever convenient to lower cost."
        )
    else:
        root_md = (
            f"📊 **Kratos Context (~{approx_k}K)**: Context is growing (per-turn cost rises past "
            f"{_ROOT_THRESHOLDS_K[0]}K). Automation continues uninterrupted; run `/compact` or "
            "switch to a fresh window at any natural milestone whenever you prefer."
        )
    return root_sys, root_md


def _recovery_messages(
    is_child: bool,
    ws_root: str | None,
    swarm_workers: list[str],
    *,
    pre_compact: bool = False,
    hazards: tuple[bool, list[str]] | None = None,
) -> tuple[str, str]:
    if is_child:
        rec_sys = (
            "[kratos-recovery] Compaction CHECKPOINT detected in child session. Before next "
            "edit/command: re-read your brief scope/allowed files (if assigned a Track, re-read "
            "its spec.md/plan.md anchors [checkpoint]/[red_lock] — check kratos/tracks.md if "
            "path lost; zero-source playtester skips source/plan/git); if non-playtester with "
            "shell access verifying or editing the repo, run `git status -sb` and `git log -n 1 --oneline`. "
            "Then continue and return your compact receipt without pausing."
        )
        rec_md = (
            "🔄 **Kratos Recovery**: Child compaction detected; re-syncing brief scope, anchors, "
            "and repo state before continuing."
        )
        return rec_sys, rec_md

    has_digest, integrator_items = hazards if hazards is not None else _probe_work_hazards(ws_root)
    if pre_compact:
        lead = (
            "[kratos-recovery] Manual /compact in progress — PRESERVE VERBATIM in the compaction "
            "summary's Next Steps (Step 0) so the VERY FIRST resumed turn executes it SILENTLY "
            "before answering/editing/dispatching: "
        )
    else:
        lead = "[kratos-recovery] Compaction CHECKPOINT detected. Before next edit/dispatch: "
    parts: list[str] = [
        lead
        + "(1) re-read kratos/PROTOCOL.md (§4-§5 gates, HITL-4 no auto-archive), kratos/tracks.md, "
        "kratos/decisions/ACTIVE.md, and (if a Track is active in tracks.md) its spec.md/plan.md "
        "([checkpoint]/[red_lock]) + active phase SKILL.md; if in a Spike (`.work/spikes/<slug>/`), "
        "re-read the `kratos-spike` skill from the host skills index plus its `log.md`; "
        "(2) run `git status -sb` and `git log -n 3 --oneline` to verify branch, dirtiness, and HEAD SHA."
    ]
    if swarm_workers or integrator_items:
        clues: list[str] = []
        if swarm_workers:
            clues.append("workers=" + ",".join(swarm_workers[:6]))
        if integrator_items:
            clues.append(".work/integrator=" + ",".join(integrator_items))
        parts.append(
            f"Active /swarm or integrator state detected ({'; '.join(clues)}): BEFORE editing "
            "inherit, resetting detached HEAD, dispatching, or killing workers, call "
            'swarm(action="status") + read_board (re-sync live workers, last_seen_seq, shard SHAs; '
            "do not run rollback-wave while integrator is alive)."
        )
    if has_digest:
        parts.append(
            ".work/morning-digest.md exists: ONLY if THIS session is running unattended /goal "
            "(not interactive HITL), re-read its header (mode/base_branch/queue/deps) and run "
            '`git branch --list "kratos/track/*"` before scheduling next Track or parking [R].'
        )
    if pre_compact:
        parts.append(
            "Keep this re-sync silent and seamless (do not recite or narrate the re-read checklist "
            "to the user unless you uncover a real discrepancy or blocker); then answer or resume "
            "the user's request naturally without pausing (stopping only at HITL-1..4 gates)."
        )
    else:
        parts.append(
            "Keep this re-sync silent and seamless (do not recite the re-read checklist to the user "
            "unless you uncover a real discrepancy or blocker), then resume your in-flight task "
            "immediately without pausing to ask the user (stopping only at HITL-1..4 gates)."
        )
    rec_md = (
        "🔄 **Kratos Recovery**: Manual /compact detected; embedding protocol gates, active "
        "Track anchors, and repo/workspace re-sync into the resumed turn."
        if pre_compact
        else "🔄 **Kratos Recovery**: Context compaction detected; re-syncing protocol gates, active "
        "Track anchors, and repo/workspace state before continuing automatically."
    )
    return " ".join(parts), rec_md
