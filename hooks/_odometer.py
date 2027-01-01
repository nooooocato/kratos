#!/usr/bin/env python3
"""PreInvocation Root odometer, session role latch, and compaction recovery for Kratos.

Pure stdlib (`python -B -S` safe). Private module loaded by `hooks/kratos_hook.py`:
- Root odometer: gentle one-shot UI cost banners (`250K`, `380K`, reset `<150K` or
  on `CHECKPOINT`) with neutral non-halting `systemMessage`. Children never halt.
- Compaction recovery (`[kratos-recovery]`): incremental O(1)-tail bounded 16MB scan
  with freshness turn cap (`<=12` post-CP turns, immune to hot-upgrade window shifts),
  manual `/compact <text>` pre-compaction piggyback with `transcript_full.jsonl`
  summary-preservation verification (seamless first-turn recovery, zero duplicate
  banners), Turn-1 `SessionStart` (`SYSTEM_SDK`)-safe role latch, lock-free `/swarm`
  worker sentinels, and junction/symlink-safe `.work/` hazard probes.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import re
import stat
import tempfile
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import _recovery as _recovery_mod


def _load_recovery_module():
    hook_dir = os.path.dirname(os.path.abspath(__file__))
    rec_path = os.path.join(hook_dir, "_recovery.py")
    spec = importlib.util.spec_from_file_location("_kratos_recovery_private", rec_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {rec_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_recovery: _recovery_mod = _load_recovery_module()

# Re-export private helpers used by `hooks/kratos_hook.py` and tests.
_is_reparse = _recovery._is_reparse
_is_regular_nonlink = _recovery._is_regular_nonlink
_is_real_dir = _recovery._is_real_dir
_entry_is_regular_nonlink = _recovery._entry_is_regular_nonlink
_valid_parent_dir = _recovery._valid_parent_dir
_session_state_key = _recovery._session_state_key
_swarm_dir_path = _recovery._swarm_dir_path
update_swarm_workers = _recovery.update_swarm_workers
_list_active_swarm_workers = _recovery._list_active_swarm_workers
_probe_work_hazards = _recovery._probe_work_hazards
_make_system_step = _recovery._make_system_step
_root_odometer_messages = _recovery._root_odometer_messages
_recovery_messages = _recovery._recovery_messages

_HEAD_SCAN_LINES = 64
_HEAD_SCAN_BYTES = 512 * 1024
_HEAD_MAX_TOTAL_BYTES = 4 * 1024 * 1024
_TAIL_CHUNK = 65536
_TAIL_MAX_SCAN = 16 * 1024 * 1024
_MAX_LINE_BYTES = 16 * 1024 * 1024
_FRESH_CP_MAX_TURNS = 12
_MAX_STATE_FILE_BYTES = 65536

_ROOT_CLEAR_BELOW = 150_000
_ROOT_THRESHOLDS_K: tuple[int, int] = (250, 380)
_VALID_ROLES = frozenset({"root", "child", "child_t1"})

_RAW_USER_INPUT_RE = re.compile(rb'"type"\s*:\s*"USER_INPUT"')
_RAW_PLANNER_RE = re.compile(rb'"type"\s*:\s*"PLANNER_RESPONSE"')
_RAW_CHECKPOINT_RE = re.compile(rb'"type"\s*:\s*"CHECKPOINT"')
_RAW_SYSTEM_MSG_RE = re.compile(rb'"type"\s*:\s*"SYSTEM_MESSAGE"')
_RAW_AGENT_SYS_SRC_RE = re.compile(rb'"source"\s*:\s*"SYSTEM"')
_RAW_SDK_SYS_SRC_RE = re.compile(rb'"source"\s*:\s*"SYSTEM_SDK"')


def _as_int(val: object) -> int:
    if isinstance(val, bool):
        return 0
    if isinstance(val, int):
        return max(0, val)
    if isinstance(val, float):
        return max(0, int(val)) if math.isfinite(val) else 0
    if isinstance(val, str):
        try:
            return max(0, int(val.strip()))
        except ValueError:
            return 0
    return 0


def _state_file_path(payload: dict, state_key: str) -> str:
    digest = hashlib.sha256(state_key.encode("utf-8", "replace")).hexdigest()[:16]
    art_dir = payload.get("artifactDirectoryPath")
    if isinstance(art_dir, str) and art_dir.strip():
        return os.path.join(art_dir.strip(), "scratch", f".kratos_odometer_{digest}.json")
    return os.path.join(tempfile.gettempdir(), f"kratos-odometer-{digest}.json")


def _load_state_ext(
    state_path: str,
) -> tuple[set[int], str, str, bool, int, str, str, str, bool, bool]:
    """Return `(fired, cp_id, role, has_cp_epoch, last_size, last_sig, pre_anchor, last_pre_user, pre_swarm, pre_digest)`."""
    empty: tuple[set[int], str, str, bool, int, str, str, str, bool, bool] = (
        set(), "", "", False, 0, "", "", "", False, False
    )
    try:
        parent = os.path.dirname(state_path)
        if parent and not _valid_parent_dir(parent):
            return empty
        st = os.lstat(state_path)
        if not stat.S_ISREG(st.st_mode) or _is_reparse(st) or st.st_size > _MAX_STATE_FILE_BYTES:
            return empty
        fd = os.open(state_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict):
        return empty
    raw = data.get("fired")
    fired = {x for x in raw if isinstance(x, int) and not isinstance(x, bool)} if isinstance(raw, list) else set()
    raw_cp_id = data.get("checkpoint_id")
    if isinstance(raw_cp_id, str) and raw_cp_id.strip():
        cp_id = raw_cp_id.strip()
    else:
        raw_cp = data.get("checkpoint_offset")
        cp_id = str(raw_cp) if isinstance(raw_cp, int) and not isinstance(raw_cp, bool) and raw_cp > 0 else ""
    raw_role = data.get("role")
    role = raw_role.strip() if isinstance(raw_role, str) and raw_role.strip() in _VALID_ROLES else ""
    has_cp_epoch = "checkpoint_id" in data or "checkpoint_offset" in data or bool(role)
    last_size = _as_int(data.get("last_scanned_size"))
    raw_sig = data.get("last_scanned_sig")
    last_sig = raw_sig.strip() if isinstance(raw_sig, str) else ""
    raw_pre = data.get("pre_compact_anchor")
    pre_anchor = raw_pre.strip() if isinstance(raw_pre, str) else ""
    raw_last_pre = data.get("last_pre_compact_user")
    last_pre_user = raw_last_pre.strip() if isinstance(raw_last_pre, str) else ""
    pre_swarm = data.get("pre_compact_swarm") is True
    pre_digest = data.get("pre_compact_digest") is True
    return (
        fired,
        cp_id,
        role,
        has_cp_epoch,
        last_size,
        last_sig,
        pre_anchor,
        last_pre_user,
        pre_swarm,
        pre_digest,
    )


def _load_state(state_path: str) -> tuple[set[int], str, str, bool, int, str]:
    """Return 6-tuple `(fired, checkpoint_id, role, has_cp_epoch, last_scanned_size, last_scanned_sig)`."""
    return _load_state_ext(state_path)[:6]


def _save_state(
    state_path: str,
    fired: set[int],
    checkpoint_id: str,
    role: str,
    last_scanned_size: int,
    last_scanned_sig: str,
    *,
    pre_compact_anchor: str = "",
    last_pre_compact_user: str = "",
    pre_compact_swarm: bool = False,
    pre_compact_digest: bool = False,
) -> bool:
    tmp_path = f"{state_path}.{os.getpid()}.tmp"
    created_tmp = False
    try:
        parent = os.path.dirname(state_path)
        if parent:
            if not _valid_parent_dir(parent, allow_missing=True):
                return False
            os.makedirs(parent, exist_ok=True)
            if not _valid_parent_dir(parent):
                return False
        if os.path.lexists(state_path) and not _is_regular_nonlink(state_path):
            return False
        if os.path.lexists(tmp_path):
            if not _is_regular_nonlink(tmp_path):
                return False
            os.unlink(tmp_path)
        payload: dict[str, object] = {
            "fired": sorted(fired),
            "checkpoint_id": str(checkpoint_id or ""),
            "role": role,
            "last_scanned_size": max(0, int(last_scanned_size)),
            "last_scanned_sig": str(last_scanned_sig or ""),
        }
        if pre_compact_anchor:
            payload["pre_compact_anchor"] = pre_compact_anchor
        if last_pre_compact_user:
            payload["last_pre_compact_user"] = last_pre_compact_user
        if pre_compact_swarm:
            payload["pre_compact_swarm"] = True
        if pre_compact_digest:
            payload["pre_compact_digest"] = True
        open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(tmp_path, open_flags, 0o600)
        created_tmp = True
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, separators=(",", ":"))
        os.replace(tmp_path, state_path)
        return True
    except OSError:
        if created_tmp:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        return False


def _detect_head_role(transcript_path: str) -> tuple[str, bool]:
    """Return `(role, saw_checkpoint)` from transcript head (`root`/`child`/`child_t1`/``).

    Distinguishes agent `SYSTEM` from `SessionStart` `SYSTEM_SDK` so a Root Turn-1
    `SessionStart` flushed before `USER_INPUT` never poisons Root into `child`.
    """
    if not transcript_path:
        return "", False
    try:
        saw_agent_sys = False
        saw_sdk_sys = False
        saw_planner = False
        saw_checkpoint = False
        total_read = 0
        with open(transcript_path, "rb") as f:
            for _ in range(_HEAD_SCAN_LINES):
                if total_read >= _HEAD_MAX_TOTAL_BYTES:
                    break
                raw_line = f.readline(_HEAD_SCAN_BYTES)
                if not raw_line:
                    break
                total_read += len(raw_line)
                if not raw_line.endswith(b"\n"):
                    if _RAW_USER_INPUT_RE.search(raw_line):
                        return "root", False
                    hit_planner = bool(_RAW_PLANNER_RE.search(raw_line))
                    hit_cp = bool(_RAW_CHECKPOINT_RE.search(raw_line))
                    hit_sys_type = bool(_RAW_SYSTEM_MSG_RE.search(raw_line))
                    hit_agent_src = bool(_RAW_AGENT_SYS_SRC_RE.search(raw_line))
                    hit_sdk_src = bool(_RAW_SDK_SYS_SRC_RE.search(raw_line))
                    prev_tail = raw_line[-64:]
                    ended_nl = False
                    while total_read < _HEAD_MAX_TOTAL_BYTES:
                        extra = f.readline(_HEAD_SCAN_BYTES)
                        if not extra:
                            break
                        total_read += len(extra)
                        win = prev_tail + extra
                        if _RAW_USER_INPUT_RE.search(win):
                            return "root", False
                        hit_planner = hit_planner or bool(_RAW_PLANNER_RE.search(win))
                        hit_cp = hit_cp or bool(_RAW_CHECKPOINT_RE.search(win))
                        hit_sys_type = hit_sys_type or bool(_RAW_SYSTEM_MSG_RE.search(win))
                        hit_agent_src = hit_agent_src or bool(_RAW_AGENT_SYS_SRC_RE.search(win))
                        hit_sdk_src = hit_sdk_src or bool(_RAW_SDK_SYS_SRC_RE.search(win))
                        prev_tail = extra[-64:]
                        if extra.endswith(b"\n"):
                            ended_nl = True
                            break
                    if hit_cp:
                        saw_checkpoint = True
                    if hit_sys_type and hit_agent_src:
                        saw_agent_sys = True
                    if hit_sys_type and hit_sdk_src:
                        saw_sdk_sys = True
                    if hit_planner:
                        saw_planner = True
                        break
                    if not ended_nl:
                        break
                    continue
                try:
                    row = json.loads(raw_line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                rtype = row.get("type")
                if rtype == "USER_INPUT":
                    return "root", False
                if rtype == "CHECKPOINT":
                    saw_checkpoint = True
                    continue
                if rtype == "PLANNER_RESPONSE":
                    saw_planner = True
                    break
                if rtype == "SYSTEM_MESSAGE":
                    src = row.get("source")
                    if src == "SYSTEM":
                        saw_agent_sys = True
                    elif src == "SYSTEM_SDK":
                        saw_sdk_sys = True
        if saw_checkpoint:
            return "", True
        if saw_agent_sys and not saw_planner:
            return "child_t1", False
        if saw_agent_sys or (saw_sdk_sys and saw_planner):
            return "child", False
        return "", False
    except OSError:
        return "", False


def is_child_session(payload: dict, *, saved_role: str = "") -> bool:
    cid = str(payload.get("conversationId") or "").strip()
    root_cid = str(payload.get("rootConversationId") or "").strip()
    if root_cid and cid:
        return cid != root_cid

    # Confirmed root/child roles stay sticky across post-compaction rewrites; tentative
    # `child_t1` re-checks head so delayed Turn-1 USER_INPUT still heals to root.
    if saved_role in {"root", "child"}:
        return saved_role == "child"

    tp = payload.get("transcriptPath")
    if not isinstance(tp, str) or not tp.strip():
        return saved_role == "child_t1"
    detected, _ = _detect_head_role(tp.strip())
    if detected == "root":
        return False
    if detected in {"child", "child_t1"}:
        return True
    return saved_role == "child_t1"


def _file_anchor_sig(f, end_pos: int) -> str:
    """768B head+mid+tail fingerprint over `[0..end_pos]` proving append-only prefix."""
    if end_pos <= 0:
        return ""
    h = hashlib.sha256()
    f.seek(0)
    if end_pos <= 768:
        h.update(f.read(end_pos))
    else:
        h.update(f.read(256))
        f.seek(end_pos // 2 - 128)
        h.update(f.read(256))
        f.seek(end_pos - 256)
        h.update(f.read(256))
    return h.hexdigest()[:16]


def _tail_context_snapshot(
    transcript_path: str, *, min_scan_pos: int = 0, min_scan_sig: str = ""
) -> tuple[int | None, str, int, int, str, bool, bytes, int | None, int]:
    """Incremental 16MB tail scan returning `(tokens, cp_id, post_cp_turns, wm_size, wm_sig, complete, cp_raw, cp_step, planner_pos)`.

    Watermark (`wm_size`) advances only to the last complete `\\n` when `complete` is True
    (never mid-line or over unscanned >16MB gaps), requiring strict file growth + matching
    head+mid+tail anchor sig to short-circuit in O(1).
    """
    empty: tuple[int | None, str, int, int, str, bool, bytes, int | None, int] = (
        None, "", 0, 0, "", False, b"", None, 0
    )
    if not transcript_path:
        return empty
    try:
        size = os.path.getsize(transcript_path)
    except OSError:
        return empty
    if size <= 0:
        return empty

    latest_tokens: int | None = None
    latest_planner_pos = 0
    post_cp_turns = 0
    effective_min_pos = 0
    complete_size = 0

    def _scan_lines(
        lines: list[bytes], block_end: int
    ) -> tuple[int | None, str, int, bool, bytes, int | None] | None:
        nonlocal latest_tokens, latest_planner_pos, post_cp_turns
        line_end = block_end
        for raw in reversed(lines):
            if latest_tokens is not None and effective_min_pos > 0 and line_end <= effective_min_pos:
                return latest_tokens, "", post_cp_turns, True, b"", None
            line_start = line_end - len(raw)
            line_end = line_start
            if b'"PLANNER_RESPONSE"' not in raw and b'"CHECKPOINT"' not in raw:
                continue
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            rtype = row.get("type")
            if rtype == "CHECKPOINT":
                cp_anchor = max(1, line_start + 1)
                cp_sig = hashlib.sha256(raw.rstrip(b"\r\n")).hexdigest()[:12]
                raw_step = row.get("step_index")
                cp_step = raw_step if isinstance(raw_step, int) and not isinstance(raw_step, bool) else None
                return (
                    (0 if latest_tokens is None else latest_tokens),
                    f"{cp_anchor}:{cp_sig}",
                    post_cp_turns,
                    True,
                    raw,
                    cp_step,
                )
            if rtype == "PLANNER_RESPONSE":
                total = _as_int(row.get("input_tokens")) + _as_int(row.get("cache_read_tokens"))
                if total > 0:
                    if latest_planner_pos == 0:
                        latest_planner_pos = max(1, line_start + 1)
                    post_cp_turns += 1
                    if latest_tokens is None:
                        latest_tokens = total
                    if post_cp_turns > _FRESH_CP_MAX_TURNS:
                        return latest_tokens, "", post_cp_turns, True, b"", None
        return None

    try:
        with open(transcript_path, "rb") as f:
            if 0 < min_scan_pos < size and min_scan_sig and _file_anchor_sig(f, min_scan_pos) == min_scan_sig:
                effective_min_pos = min_scan_pos
            pos = size
            carry_chunks: list[bytes] = []
            carry_len, carry_end, carry_dropped, scanned = 0, size, False, 0
            hit: tuple[int | None, str, int, bool, bytes, int | None] | None = None

            while pos > 0 and scanned < _TAIL_MAX_SCAN:
                if (
                    latest_tokens is not None
                    and effective_min_pos > 0
                    and pos <= effective_min_pos
                    and (not carry_chunks or carry_end <= effective_min_pos)
                ):
                    break
                step = min(_TAIL_CHUNK, pos)
                pos -= step
                scanned += step
                f.seek(pos)
                chunk = f.read(step)

                last_nl = chunk.rfind(b"\n")
                if last_nl == -1:
                    carry_len += len(chunk)
                    if not carry_dropped:
                        if carry_len > _MAX_LINE_BYTES:
                            carry_chunks.clear()
                            carry_dropped = True
                        else:
                            carry_chunks.append(chunk)
                    continue

                if complete_size == 0:
                    complete_size = pos + last_nl + 1
                first_nl = chunk.find(b"\n") if pos > 0 else -1
                tail_part = chunk[last_nl + 1 :]
                if not carry_dropped and (tail_part or carry_chunks):
                    if tail_part:
                        carry_chunks.append(tail_part)
                    tail_line = b"".join(reversed(carry_chunks))
                    if b'"CHECKPOINT"' in tail_line or b'"PLANNER_RESPONSE"' in tail_line:
                        hit = _scan_lines([tail_line], carry_end)
                        if hit is not None:
                            break

                mid = chunk[first_nl + 1 : last_nl + 1] if pos > 0 else chunk[: last_nl + 1]
                if mid and (b'"CHECKPOINT"' in mid or b'"PLANNER_RESPONSE"' in mid):
                    hit = _scan_lines(mid.splitlines(keepends=True), pos + last_nl + 1)
                    if hit is not None:
                        break

                if pos > 0:
                    new_carry = chunk[: first_nl + 1]
                    carry_chunks, carry_len, carry_end, carry_dropped = [new_carry], len(new_carry), pos + first_nl + 1, False
                else:
                    carry_chunks, carry_len, carry_end, carry_dropped = [], 0, 0, False

            if hit is None and not carry_dropped and carry_chunks and (
                latest_tokens is None or effective_min_pos == 0 or carry_end > effective_min_pos
            ):
                leftover = b"".join(reversed(carry_chunks))
                if b'"CHECKPOINT"' in leftover or b'"PLANNER_RESPONSE"' in leftover:
                    hit = _scan_lines([leftover], carry_end)

            wm_sig = _file_anchor_sig(f, complete_size) if complete_size > 0 else ""
            if hit is not None:
                return hit[0], hit[1], hit[2], complete_size, wm_sig, hit[3], hit[4], hit[5], latest_planner_pos
            reached_bound = pos == 0 or (
                latest_tokens is not None and effective_min_pos > 0 and pos <= effective_min_pos
            )
            return latest_tokens, "", post_cp_turns, complete_size, wm_sig, reached_bound, b"", None, latest_planner_pos
    except OSError:
        return empty


def tail_context_tokens(transcript_path: str) -> int | None:
    """Return latest prompt context tokens (`input + cache_read`), or `0` on CHECKPOINT."""
    tokens, _, _, _, _, _, _, _, _ = _tail_context_snapshot(transcript_path)
    return tokens


def _anchor_offset(anchor: str) -> int:
    head = anchor.split(":", 1)[0]
    return int(head) if head.isdigit() else 0


def handle_pre_invocation(payload: dict, *, ws_root: str | None = None) -> dict:
    tp = payload.get("transcriptPath")
    if not isinstance(tp, str) or not tp.strip():
        return {}
    tp_clean = tp.strip()
    state_key = _session_state_key(payload)
    if not state_key:
        return {}

    state_path = _state_file_path(payload, state_key)
    (
        fired,
        saved_cp_id,
        saved_role,
        has_cp_epoch,
        last_scanned_size,
        last_scanned_sig,
        pre_anchor,
        last_pre_user,
        pre_swarm,
        pre_digest,
    ) = _load_state_ext(state_path)

    (
        tokens,
        cp_id,
        post_cp_turns,
        wm_size,
        wm_sig,
        scan_complete,
        cp_raw,
        cp_step,
        latest_planner_pos,
    ) = _tail_context_snapshot(
        tp_clean, min_scan_pos=last_scanned_size, min_scan_sig=last_scanned_sig
    )

    # Real Turn-1 startup (before first PLANNER_RESPONSE): arm `has_cp_epoch` immediately
    # and latch definitive role (`SYSTEM_SDK` alone stays `""` so Root isn't poisoned).
    # Never advance watermark over unscanned gaps (e.g. >16MB post-CP tool burst).
    if tokens is None:
        cid = str(payload.get("conversationId") or "").strip()
        root_cid = str(payload.get("rootConversationId") or "").strip()
        if root_cid and cid:
            t1_role = "child" if cid != root_cid else "root"
        elif saved_role in {"root", "child"}:
            t1_role = saved_role
        else:
            det, _ = _detect_head_role(tp_clean)
            t1_role = det if det else saved_role
        next_size, next_sig = (
            (wm_size, wm_sig)
            if scan_complete and last_scanned_size == 0
            else (last_scanned_size, last_scanned_sig)
        )
        if (
            t1_role != saved_role
            or not has_cp_epoch
            or next_size != last_scanned_size
            or next_sig != last_scanned_sig
        ):
            _save_state(
                state_path,
                fired,
                saved_cp_id,
                t1_role,
                next_size,
                next_sig,
                pre_compact_anchor=pre_anchor,
                last_pre_compact_user=last_pre_user,
                pre_compact_swarm=pre_swarm,
                pre_compact_digest=pre_digest,
            )
        return {}

    is_child = is_child_session(payload, saved_role=saved_role)
    cur_role = "child" if is_child else "root"

    steps: list[dict] = []
    next_size, next_sig = (wm_size, wm_sig) if scan_complete else (last_scanned_size, last_scanned_sig)
    state_dirty = next_size != last_scanned_size or next_sig != last_scanned_sig
    suppress_odometer = False

    if saved_role != cur_role:
        if saved_role in {"root", "child"}:
            fired = set()
        state_dirty = True

    inv_num = payload.get("invocationNum")
    is_inv_zero = isinstance(inv_num, int) and not isinstance(inv_num, bool) and inv_num == 0
    lui_is_compact_text = _recovery.is_manual_compact_with_text(payload.get("lastUserInput"))

    # Pre-compaction piggyback for Root manual `/compact <trailing text>`:
    # Host runs PreInvocation BEFORE CHECKPOINT and immediately invokes the 1st post-CP
    # PLANNER_RESPONSE without re-running PreInvocation. Injecting here lets the compaction
    # summarizer embed `[kratos-recovery]` as Step 0 so the 1st resumed turn re-syncs silently.
    pre_compact_fired = False
    if not is_child and is_inv_zero and lui_is_compact_text:
        user_anchor = _recovery.extract_trailing_compact_user_anchor(tp_clean)
        if user_anchor and user_anchor != last_pre_user:
            swarm_workers = _list_active_swarm_workers(payload, state_key)
            hazards = _probe_work_hazards(ws_root)
            steps.append(
                _make_system_step(
                    *_recovery_messages(
                        False, ws_root, swarm_workers, pre_compact=True, hazards=hazards
                    )
                )
            )
            if cp_id and cp_id != saved_cp_id:
                saved_cp_id = cp_id
            pre_anchor = user_anchor
            last_pre_user = user_anchor
            pre_swarm = bool(swarm_workers or hazards[1])
            pre_digest = hazards[0]
            pre_compact_fired = True
            suppress_odometer = True
            state_dirty = True

    if not pre_compact_fired:
        if cp_id and cp_id != saved_cp_id:
            if saved_cp_id.isdigit() and cp_id.split(":", 1)[0] == saved_cp_id:
                saved_cp_id = cp_id
                state_dirty = True
            else:
                is_fresh_compaction = (has_cp_epoch and post_cp_turns <= _FRESH_CP_MAX_TURNS) or post_cp_turns <= 1
                saved_cp_id = cp_id
                state_dirty = True
                cp_off = _anchor_offset(cp_id)
                consumed_pre = (
                    bool(pre_anchor)
                    and not is_child
                    and not _recovery.has_intervening_turn_before_cp(tp_clean, pre_anchor, cp_off)
                )
                req_swarm = pre_swarm
                req_digest = pre_digest
                if pre_anchor or pre_swarm or pre_digest:
                    pre_anchor, pre_swarm, pre_digest = "", False, False
                if is_fresh_compaction:
                    fired = set()
                    swarm_workers = [] if is_child else _list_active_swarm_workers(payload, state_key)
                    hazards = (False, []) if is_child else _probe_work_hazards(ws_root)
                    preserved = consumed_pre and _recovery.checkpoint_preserved_recovery(
                        tp_clean,
                        cp_raw,
                        cp_step,
                        require_swarm=bool(req_swarm or swarm_workers or hazards[1]),
                        require_digest=bool(req_digest or hazards[0]),
                    )
                    if not preserved:
                        suppress_odometer = True
                        steps.append(
                            _make_system_step(
                                *_recovery_messages(
                                    is_child, ws_root, swarm_workers, pre_compact=False, hazards=hazards
                                )
                            )
                        )
        elif pre_anchor:
            # Expire pending pre-compact flag if a turn progressed or user moved on without CHECKPOINT.
            armed_off = _anchor_offset(pre_anchor)
            if (armed_off > 0 and latest_planner_pos > armed_off) or (is_inv_zero and not lui_is_compact_text):
                pre_anchor, pre_swarm, pre_digest = "", False, False
                state_dirty = True

    if not is_child:
        if pre_compact_fired or pre_anchor:
            pass
        elif tokens < _ROOT_CLEAR_BELOW:
            if fired:
                fired = set()
                state_dirty = True
        else:
            approx_k = tokens // 1000
            crossed = [k for k in _ROOT_THRESHOLDS_K if tokens >= k * 1000]
            if crossed and max(crossed) not in fired:
                if suppress_odometer:
                    fired.add(_ROOT_THRESHOLDS_K[0])
                    state_dirty = True
                else:
                    fired, state_dirty = fired | set(crossed), True
                    lvl = "strong" if max(crossed) >= _ROOT_THRESHOLDS_K[1] else "soft"
                    steps.append(_make_system_step(*_root_odometer_messages(lvl, approx_k)))

    if steps:
        if not _save_state(
            state_path,
            fired,
            saved_cp_id,
            cur_role,
            next_size,
            next_sig,
            pre_compact_anchor=pre_anchor,
            last_pre_compact_user=last_pre_user,
            pre_compact_swarm=pre_swarm,
            pre_compact_digest=pre_digest,
        ):
            return {}
        return {"injectSteps": steps}
    if state_dirty:
        _save_state(
            state_path,
            fired,
            saved_cp_id,
            cur_role,
            next_size,
            next_sig,
            pre_compact_anchor=pre_anchor,
            last_pre_compact_user=last_pre_user,
            pre_compact_swarm=pre_swarm,
            pre_compact_digest=pre_digest,
        )
    return {}
