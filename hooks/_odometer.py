#!/usr/bin/env python3
"""PreInvocation Root odometer, session role latch, and compaction recovery for Kratos.

Pure stdlib (`python -B -S` safe). Private module loaded by `hooks/kratos_hook.py`:
- Root odometer: gentle one-shot UI cost banners (`250K`, `380K`, reset `<150K` or
  on `CHECKPOINT`) with neutral non-halting `systemMessage`. Children never halt.
- Compaction recovery (`[kratos-recovery]`): incremental O(1)-tail bounded 16MB scan
  with freshness turn cap (`<=12` post-CP turns, immune to hot-upgrade window shifts),
  Turn-1 `SessionStart` (`SYSTEM_SDK`)-safe role latch, lock-free `/swarm` worker
  sentinels, and junction/symlink-safe `.work/` hazard probes.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tempfile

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

_MAX_SWARM_TRACKED = 64
_MAX_INTEGRATOR_DIR_SCAN = 4096
_MAX_INTEGRATOR_STATS = 64
_INTEGRATOR_SENTINELS = ("wave-inflight.json", "red-inflight.json", "preflight-inflight.json")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,128}$")
_SWARM_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
_RESERVED_SWARM_NAMES = frozenset({"all", "coordinator"})
_VALID_ROLES = frozenset({"root", "child", "child_t1"})

_RAW_USER_INPUT_RE = re.compile(rb'"type"\s*:\s*"USER_INPUT"')
_RAW_PLANNER_RE = re.compile(rb'"type"\s*:\s*"PLANNER_RESPONSE"')
_RAW_CHECKPOINT_RE = re.compile(rb'"type"\s*:\s*"CHECKPOINT"')
_RAW_SYSTEM_MSG_RE = re.compile(rb'"type"\s*:\s*"SYSTEM_MESSAGE"')
_RAW_AGENT_SYS_SRC_RE = re.compile(rb'"source"\s*:\s*"SYSTEM"')
_RAW_SDK_SYS_SRC_RE = re.compile(rb'"source"\s*:\s*"SYSTEM_SDK"')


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


def _session_state_key(payload: dict) -> str:
    raw_cid = str(payload.get("conversationId") or "").strip()
    if raw_cid:
        return raw_cid
    tp = payload.get("transcriptPath")
    if isinstance(tp, str) and tp.strip():
        return f"tp:{os.path.normcase(os.path.abspath(tp.strip()))}"
    return ""


def _state_file_path(payload: dict, state_key: str) -> str:
    digest = hashlib.sha256(state_key.encode("utf-8", "replace")).hexdigest()[:16]
    art_dir = payload.get("artifactDirectoryPath")
    if isinstance(art_dir, str) and art_dir.strip():
        return os.path.join(art_dir.strip(), "scratch", f".kratos_odometer_{digest}.json")
    return os.path.join(tempfile.gettempdir(), f"kratos-odometer-{digest}.json")


def _swarm_dir_path(payload: dict, state_key: str) -> str:
    digest = hashlib.sha256(state_key.encode("utf-8", "replace")).hexdigest()[:16]
    art_dir = payload.get("artifactDirectoryPath")
    if isinstance(art_dir, str) and art_dir.strip():
        return os.path.join(art_dir.strip(), "scratch", f".kratos_swarm_{digest}")
    return os.path.join(tempfile.gettempdir(), f"kratos-swarm-{digest}")


def _valid_parent_dir(parent: str, *, allow_missing: bool = False) -> bool:
    if not parent:
        return True
    if os.path.basename(parent) == "scratch":
        art_dir = os.path.dirname(parent)
        if art_dir and (os.path.lexists(art_dir) or not allow_missing) and not _is_real_dir(art_dir):
            return False
    return _is_real_dir(parent) if os.path.lexists(parent) else allow_missing


def _load_state(state_path: str) -> tuple[set[int], str, str, bool, int, str]:
    """Return `(fired, checkpoint_id, role, has_cp_epoch, last_scanned_size, last_scanned_sig)`."""
    try:
        parent = os.path.dirname(state_path)
        if parent and not _valid_parent_dir(parent):
            return set(), "", "", False, 0, ""
        st = os.lstat(state_path)
        if not stat.S_ISREG(st.st_mode) or _is_reparse(st) or st.st_size > _MAX_STATE_FILE_BYTES:
            return set(), "", "", False, 0, ""
        fd = os.open(state_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return set(), "", "", False, 0, ""
    if not isinstance(data, dict):
        return set(), "", "", False, 0, ""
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
    return fired, cp_id, role, has_cp_epoch, last_size, last_sig


def _save_state(
    state_path: str,
    fired: set[int],
    checkpoint_id: str,
    role: str,
    last_scanned_size: int,
    last_scanned_sig: str,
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
) -> tuple[int | None, str, int, int, str, bool]:
    """Incremental 16MB tail scan returning `(tokens, cp_id, post_cp_turns, wm_size, wm_sig, complete)`.

    Watermark (`wm_size`) advances only to the last complete `\\n` when `complete` is True
    (never mid-line or over unscanned >16MB gaps), requiring strict file growth + matching
    head+mid+tail anchor sig to short-circuit in O(1).
    """
    if not transcript_path:
        return None, "", 0, 0, "", False
    try:
        size = os.path.getsize(transcript_path)
    except OSError:
        return None, "", 0, 0, "", False
    if size <= 0:
        return None, "", 0, 0, "", False

    latest_tokens: int | None = None
    post_cp_turns = 0
    effective_min_pos = 0
    complete_size = 0

    def _scan_lines(lines: list[bytes], block_end: int) -> tuple[int | None, str, int, bool] | None:
        nonlocal latest_tokens, post_cp_turns
        line_end = block_end
        for raw in reversed(lines):
            if latest_tokens is not None and effective_min_pos > 0 and line_end <= effective_min_pos:
                return latest_tokens, "", post_cp_turns, True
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
                return (0 if latest_tokens is None else latest_tokens), f"{cp_anchor}:{cp_sig}", post_cp_turns, True
            if rtype == "PLANNER_RESPONSE":
                total = _as_int(row.get("input_tokens")) + _as_int(row.get("cache_read_tokens"))
                if total > 0:
                    post_cp_turns += 1
                    if latest_tokens is None:
                        latest_tokens = total
                    if post_cp_turns > _FRESH_CP_MAX_TURNS:
                        return latest_tokens, "", post_cp_turns, True
        return None

    try:
        with open(transcript_path, "rb") as f:
            if 0 < min_scan_pos < size and min_scan_sig and _file_anchor_sig(f, min_scan_pos) == min_scan_sig:
                effective_min_pos = min_scan_pos
            pos = size
            carry_chunks: list[bytes] = []
            carry_len, carry_end, carry_dropped, scanned = 0, size, False, 0
            hit: tuple[int | None, str, int, bool] | None = None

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
                return hit[0], hit[1], hit[2], complete_size, wm_sig, hit[3]
            reached_bound = pos == 0 or (
                latest_tokens is not None and effective_min_pos > 0 and pos <= effective_min_pos
            )
            return latest_tokens, "", post_cp_turns, complete_size, wm_sig, reached_bound
    except OSError:
        return None, "", 0, 0, "", False


def tail_context_tokens(transcript_path: str) -> int | None:
    """Return latest prompt context tokens (`input + cache_read`), or `0` on CHECKPOINT."""
    tokens, _, _, _, _, _ = _tail_context_snapshot(transcript_path)
    return tokens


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
    is_child: bool, ws_root: str | None, swarm_workers: list[str]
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

    has_digest, integrator_items = _probe_work_hazards(ws_root)
    parts: list[str] = [
        "[kratos-recovery] Compaction CHECKPOINT detected. Before next edit/dispatch: "
        "(1) re-read kratos/PROTOCOL.md (§4-§5 gates, HITL-4 no auto-archive), kratos/tracks.md, "
        "kratos/decisions/ACTIVE.md, and (if a Track is active in tracks.md) its spec.md/plan.md "
        "([checkpoint]/[red_lock]) + active phase SKILL.md; "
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
    parts.append(
        "Then resume your in-flight task immediately without pausing to ask the user "
        "(stopping only at HITL-1..4 gates)."
    )
    rec_md = (
        "🔄 **Kratos Recovery**: Context compaction detected; re-syncing protocol gates, active "
        "Track anchors, and repo/workspace state before continuing automatically."
    )
    return " ".join(parts), rec_md


def handle_pre_invocation(payload: dict, *, ws_root: str | None = None) -> dict:
    tp = payload.get("transcriptPath")
    if not isinstance(tp, str) or not tp.strip():
        return {}
    tp_clean = tp.strip()
    state_key = _session_state_key(payload)
    if not state_key:
        return {}

    state_path = _state_file_path(payload, state_key)
    fired, saved_cp_id, saved_role, has_cp_epoch, last_scanned_size, last_scanned_sig = _load_state(state_path)
    tokens, cp_id, post_cp_turns, wm_size, wm_sig, scan_complete = _tail_context_snapshot(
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
            _save_state(state_path, fired, saved_cp_id, t1_role, next_size, next_sig)
        return {}

    is_child = is_child_session(payload, saved_role=saved_role)
    cur_role = "child" if is_child else "root"

    steps: list[dict] = []
    next_size, next_sig = (wm_size, wm_sig) if scan_complete else (last_scanned_size, last_scanned_sig)
    state_dirty = next_size != last_scanned_size or next_sig != last_scanned_sig
    emitted_recovery = False

    if saved_role != cur_role:
        if saved_role in {"root", "child"}:
            fired = set()
        state_dirty = True

    if cp_id and cp_id != saved_cp_id:
        if saved_cp_id.isdigit() and cp_id.split(":", 1)[0] == saved_cp_id:
            saved_cp_id = cp_id
            state_dirty = True
        else:
            is_fresh_compaction = (has_cp_epoch and post_cp_turns <= _FRESH_CP_MAX_TURNS) or post_cp_turns <= 1
            saved_cp_id = cp_id
            state_dirty = True
            if is_fresh_compaction:
                fired = set()
                emitted_recovery = True
                swarm_workers = [] if is_child else _list_active_swarm_workers(payload, state_key)
                steps.append(_make_system_step(*_recovery_messages(is_child, ws_root, swarm_workers)))

    if not is_child:
        if tokens < _ROOT_CLEAR_BELOW:
            if fired:
                fired = set()
                state_dirty = True
        else:
            approx_k = tokens // 1000
            crossed = [k for k in _ROOT_THRESHOLDS_K if tokens >= k * 1000]
            if crossed and max(crossed) not in fired:
                if emitted_recovery:
                    fired.add(_ROOT_THRESHOLDS_K[0])
                    state_dirty = True
                else:
                    fired, state_dirty = fired | set(crossed), True
                    lvl = "strong" if max(crossed) >= _ROOT_THRESHOLDS_K[1] else "soft"
                    steps.append(_make_system_step(*_root_odometer_messages(lvl, approx_k)))

    if steps:
        if not _save_state(state_path, fired, saved_cp_id, cur_role, next_size, next_sig):
            return {}
        return {"injectSteps": steps}
    if state_dirty:
        _save_state(state_path, fired, saved_cp_id, cur_role, next_size, next_sig)
    return {}
