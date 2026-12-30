#!/usr/bin/env python3
"""PreInvocation odometer, session role latch, and compaction recovery for Kratos.

Pure stdlib (`python -B -S` safe). Imported by `hooks/kratos_hook.py`:
- Root odometer: gentle one-shot UI cost banners (`250K`, `380K`, reset `<150K` or
  on `CHECKPOINT`) with pink-elephant-scrubbed non-halting `systemMessage`.
- Child odometer: `180K` soft / `240K` hard yield + `kratos_ctl.py salvage` /
  `>=280K` `+30K` critical abort (rotates exhausted workers so automation finishes).
- Compaction recovery (`[kratos-recovery]`): O(N) 16MB chunk-filtered tail scan
  (with 32MB oversized single-line skip & >4MB target re-read), Turn-1 role latch
  safe against `SessionStart` (`SYSTEM_SDK`) before `USER_INPUT`, and conditional
  `.work/` + `/swarm` hazard probes via `hooks/_work_state.py`.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import _work_state as _work_state_mod


def _load_work_state():
    hook_dir = os.path.dirname(os.path.abspath(__file__))
    ws_path = os.path.join(hook_dir, "_work_state.py")
    spec = importlib.util.spec_from_file_location("_kratos_work_state_private", ws_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {ws_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_ws: _work_state_mod = _load_work_state()
update_swarm_workers = _ws.update_swarm_workers

_HEAD_SCAN_LINES = 64
_HEAD_SCAN_BYTES = 512 * 1024
_MAX_OVERSIZED_SCAN_BYTES = 32 * 1024 * 1024
_TAIL_CHUNK = 65536
_TAIL_MAX_SCAN = 16 * 1024 * 1024
_MAX_CARRY_RETAIN = 4 * 1024 * 1024

# (clear_below_tokens, (soft_k, strong_k), crit_start_k, crit_step_k, crit_hyst_k)
_ROOT_ODO: tuple[int, tuple[int, int], int, int, int] = (150_000, (250, 380), 0, 0, 0)
_CHILD_ODO: tuple[int, tuple[int, int], int, int, int] = (110_000, (180, 240), 280, 30, 15)

_RAW_USER_INPUT_RE = re.compile(rb'"type"\s*:\s*"USER_INPUT"')
_RAW_PLANNER_RE = re.compile(rb'"type"\s*:\s*"PLANNER_RESPONSE"')
_RAW_CHECKPOINT_RE = re.compile(rb'"type"\s*:\s*"CHECKPOINT"')
_RAW_TARGET_TYPE_RE = re.compile(rb'"type"\s*:\s*"(?:CHECKPOINT|PLANNER_RESPONSE)"')
_RAW_SYSTEM_MSG_RE = re.compile(rb'"type"\s*:\s*"SYSTEM_MESSAGE"')
_RAW_AGENT_SYS_SRC_RE = re.compile(rb'"source"\s*:\s*"SYSTEM"')
_RAW_SDK_SYS_SRC_RE = re.compile(rb'"source"\s*:\s*"SYSTEM_SDK"')


def _kratos_ctl_path() -> str:
    plugin_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(plugin_root, "scripts", "kratos_ctl.py").replace("\\", "/")


def _as_int(val: object) -> int:
    if isinstance(val, bool):
        return 0
    if isinstance(val, int):
        return max(0, val)
    if isinstance(val, float):
        if not math.isfinite(val):
            return 0
        return max(0, int(val))
    if isinstance(val, str):
        try:
            return max(0, int(val.strip()))
        except ValueError:
            return 0
    return 0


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
                if total_read >= _MAX_OVERSIZED_SCAN_BYTES:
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
                    while total_read < _MAX_OVERSIZED_SCAN_BYTES:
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


def _tail_context_snapshot(transcript_path: str) -> tuple[int | None, str, int]:
    """O(N) 16MB chunk-filtered backward tail-read (32MB oversized skip + >4MB target re-read)."""
    if not transcript_path:
        return None, "", 0
    try:
        size = os.path.getsize(transcript_path)
    except OSError:
        return None, "", 0
    if size <= 0:
        return None, "", 0

    latest_tokens: int | None = None
    post_cp_turns = 0
    oversized_rereads = 0

    def _scan_lines(lines: list[bytes], block_end: int) -> tuple[int | None, str, int] | None:
        nonlocal latest_tokens, post_cp_turns
        line_end = block_end
        for raw in reversed(lines):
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
                cp_id = f"{cp_anchor}:{cp_sig}"
                if latest_tokens is None:
                    return 0, cp_id, post_cp_turns
                return latest_tokens, cp_id, post_cp_turns
            if rtype == "PLANNER_RESPONSE":
                total = _as_int(row.get("input_tokens")) + _as_int(row.get("cache_read_tokens"))
                if total > 0:
                    post_cp_turns += 1
                    if latest_tokens is None:
                        latest_tokens = total
        return None

    def _reread_oversized(f, line_start: int, line_end: int) -> tuple[int | None, str, int] | None:
        nonlocal oversized_rereads
        line_len = line_end - line_start
        if line_len <= 0 or line_len > _MAX_OVERSIZED_SCAN_BYTES:
            return None
        if oversized_rereads + line_len > _MAX_OVERSIZED_SCAN_BYTES:
            return None
        oversized_rereads += line_len
        f.seek(line_start)
        return _scan_lines([f.read(line_len)], line_end)

    try:
        with open(transcript_path, "rb") as f:
            pos = size
            carry_chunks: list[bytes] = []
            carry_len = 0
            carry_end = size
            carry_dropped = False
            carry_saw_target = False
            carry_prev_head = b""
            scanned = 0
            oversized_skipped = 0

            while pos > 0 and scanned < _MAX_OVERSIZED_SCAN_BYTES:
                inflight_carry = 0 if carry_dropped else carry_len
                if (scanned - oversized_skipped - inflight_carry) >= _TAIL_MAX_SCAN:
                    break
                step = min(_TAIL_CHUNK, pos)
                pos -= step
                scanned += step
                f.seek(pos)
                chunk = f.read(step)

                last_nl = chunk.rfind(b"\n")
                if last_nl == -1:
                    if not carry_saw_target and _RAW_TARGET_TYPE_RE.search(chunk + carry_prev_head):
                        carry_saw_target = True
                    carry_prev_head = chunk[:64]
                    carry_len += len(chunk)
                    if carry_dropped:
                        oversized_skipped += len(chunk)
                    elif carry_len > _MAX_CARRY_RETAIN:
                        carry_chunks.clear()
                        carry_dropped = True
                        oversized_skipped += carry_len
                    else:
                        carry_chunks.append(chunk)
                    continue

                first_nl = chunk.find(b"\n") if pos > 0 else -1
                tail_part = chunk[last_nl + 1 :]
                if carry_dropped:
                    oversized_skipped += len(tail_part)
                    if not carry_saw_target and _RAW_TARGET_TYPE_RE.search(tail_part + carry_prev_head):
                        carry_saw_target = True
                    if carry_saw_target:
                        hit = _reread_oversized(f, pos + last_nl + 1, carry_end)
                        if hit is not None:
                            return hit
                elif tail_part or carry_chunks:
                    if tail_part:
                        carry_chunks.append(tail_part)
                    tail_line = b"".join(reversed(carry_chunks))
                    if b'"CHECKPOINT"' in tail_line or b'"PLANNER_RESPONSE"' in tail_line:
                        hit = _scan_lines([tail_line], carry_end)
                        if hit is not None:
                            return hit

                mid = chunk[first_nl + 1 : last_nl + 1] if pos > 0 else chunk[: last_nl + 1]
                if mid and (b'"CHECKPOINT"' in mid or b'"PLANNER_RESPONSE"' in mid):
                    hit = _scan_lines(mid.splitlines(keepends=True), pos + last_nl + 1)
                    if hit is not None:
                        return hit

                if pos > 0:
                    new_carry = chunk[: first_nl + 1]
                    carry_chunks = [new_carry]
                    carry_len = len(new_carry)
                    carry_end = pos + first_nl + 1
                    carry_dropped = False
                    carry_saw_target = bool(_RAW_TARGET_TYPE_RE.search(new_carry))
                    carry_prev_head = new_carry[:64]
                else:
                    carry_chunks = []
                    carry_len = 0
                    carry_end = 0
                    carry_dropped = False
                    carry_saw_target = False
                    carry_prev_head = b""

            if carry_dropped:
                if pos == 0 and carry_saw_target:
                    hit = _reread_oversized(f, 0, carry_end)
                    if hit is not None:
                        return hit
            elif carry_chunks:
                leftover = b"".join(reversed(carry_chunks))
                if b'"CHECKPOINT"' in leftover or b'"PLANNER_RESPONSE"' in leftover:
                    hit = _scan_lines([leftover], carry_end)
                    if hit is not None:
                        return hit
    except OSError:
        return None, "", 0
    return latest_tokens, "", post_cp_turns


def tail_context_tokens(transcript_path: str) -> int | None:
    """Return latest prompt context tokens (`input + cache_read`), or `0` on CHECKPOINT."""
    tokens, _, _ = _tail_context_snapshot(transcript_path)
    return tokens


def _make_system_step(sys_msg: str, user_md: str) -> dict:
    return {"systemMessage": {"systemMessage": sys_msg, "metadata": {"user_markdown": user_md}}}


def _odometer_messages(
    is_child: bool, level: str, approx_k: int, thresholds_k: tuple[int, int], crit_start_k: int
) -> tuple[str, str]:
    soft_k, strong_k = thresholds_k
    if is_child:
        ctl_path = _kratos_ctl_path()
        salvage_cmd = f'python -B "{ctl_path}" salvage --repo . --track <track_id>'
        if level == "critical":
            return (
                f"[kratos-odometer] CHILD CRITICAL (~{approx_k}K >= {crit_start_k}K): Context "
                "dangerously high. Abort work immediately. If read-only or tree is clean, touch "
                "nothing and return your concise findings/handoff. If uncommitted changes (outside "
                f".work/) exist, NEVER create wip: commits; run `{salvage_cmd}` (add "
                "--locks-from-plan <plan.md> if locked; if salvage exits non-zero/BLOCKED, do NOT "
                "discard work or force-clean—return the BLOCKED reason as-is for Coordinator) and "
                "return your handoff receipt (BASE_HEAD, PATCH path, checks, remaining items) NOW.",
                f"🛑 **Kratos Child Odometer (Critical)**: Subagent context reached **~{approx_k}K** "
                "tokens. Abort work immediately; leave read-only/clean tree untouched or salvage "
                "uncommitted changes via `kratos_ctl.py salvage` (no `wip:` commits) and return NOW.",
            )
        if level == "strong":
            return (
                f"[kratos-odometer] CHILD HARD YIELD (~{approx_k}K >= {strong_k}K): STOP new "
                "exploration/edits immediately. If read-only or tree is clean, touch nothing and "
                "return your concise findings/handoff. If uncommitted changes (outside .work/) "
                f"exist, NEVER create wip: commits; run `{salvage_cmd}` (add --locks-from-plan "
                "<plan.md> if locked; if salvage exits non-zero/BLOCKED, do NOT discard work or "
                "force-clean—return the BLOCKED reason as-is for Coordinator) and return a "
                "<=10-line receipt (BASE_HEAD, PATCH path, checks, remaining items) and stop.",
                f"⚠️ **Kratos Child Odometer (Hard Yield)**: Subagent context reached **~{approx_k}K** "
                "tokens. Stop new edits/exploration; leave read-only/clean tree untouched or run "
                "`kratos_ctl.py salvage` (no `wip:` commits) and return handoff receipt NOW.",
            )
        return (
            f"[kratos-odometer] CHILD SOFT (~{approx_k}K >= {soft_k}K): Finish only the current "
            "atomic Milestone/task cleanly (or stop at the next clean commit boundary if large) "
            "and return your concise findings/receipt (for coding tasks: <=10 lines with SHA, "
            "files, checks, next anchor). Do NOT start another Milestone or expand scope.",
            f"⏱️ **Kratos Child Odometer**: Subagent context reached **~{approx_k}K** tokens. "
            "Finish only the current atomic Milestone/task cleanly and return a compact receipt "
            "(do not start another Milestone).",
        )

    root_sys = (
        f"[kratos-odometer] Info only (user UI already notified): Root context ~{approx_k}K tokens. "
        "Keep executing normally; do NOT pause, stop early, ask the user, or echo this notice "
        "([kratos-recovery] handles compaction rollover automatically)."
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
            f"{soft_k}K). Automation continues uninterrupted; run `/compact` or switch to a fresh "
            "window at any natural milestone whenever you prefer."
        )
    return root_sys, root_md


def _recovery_messages(
    is_child: bool, ws_root: str | None, swarm_workers: list[str]
) -> tuple[str, str]:
    if is_child:
        rec_sys = (
            "[kratos-recovery] Compaction CHECKPOINT detected in child session. Before next "
            "edit/command: re-read your brief scope/allowed files (if assigned a Track, re-read "
            "its spec.md/plan.md anchors [checkpoint]/[red_lock]/first_review_HEAD — check "
            "kratos/tracks.md if path lost; zero-source playtester skips source/plan/git); "
            "if non-playtester with shell access verifying or editing the repo, run `git status -sb` "
            "and `git log -n 1 --oneline`. Then continue and return your compact receipt without pausing."
        )
        rec_md = (
            "🔄 **Kratos Recovery**: Child compaction detected; re-syncing brief scope, anchors, "
            "and repo state before continuing."
        )
        return rec_sys, rec_md

    has_digest, salvage_items, integrator_items = _ws.probe_work_hazards(ws_root)
    parts: list[str] = [
        "[kratos-recovery] Compaction CHECKPOINT detected. Before next edit/dispatch: "
        "(1) re-read kratos/PROTOCOL.md (§4-§5 gates, HITL-4 no auto-archive), kratos/tracks.md, "
        "kratos/decisions/ACTIVE.md, and (if a Track is active in tracks.md) its spec.md/plan.md "
        "([checkpoint]/[red_lock]/first_review_HEAD) + active phase SKILL.md; "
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
    if salvage_items:
        parts.append(
            f"Pending gitignored salvage patch(es): {', '.join(salvage_items)} — pass to cold retry "
            "subagent (`git apply --check && git apply`; delete after clean commit; max 1 retry before BLOCKED)."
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
    state_key = _ws.session_state_key(payload)
    if not state_key:
        return {}

    state_path = _ws.state_file_path(payload, state_key)
    fired, last_critical_k, saved_cp_id, saved_role, has_cp_epoch = _ws.load_state(state_path)
    tokens, cp_id, post_cp_turns = _tail_context_snapshot(tp_clean)

    # Real Turn-1 startup (before first PLANNER_RESPONSE): arm `has_cp_epoch` immediately
    # and latch definitive role (`SYSTEM_SDK` alone stays `""` so Root isn't poisoned).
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
        if t1_role != saved_role or not has_cp_epoch:
            _ws.save_state(state_path, fired, last_critical_k, saved_cp_id, t1_role)
        return {}

    is_child = is_child_session(payload, saved_role=saved_role)
    cur_role = "child" if is_child else "root"
    clear_below, thresholds_k, crit_start_k, crit_step_k, crit_hyst_k = (
        _CHILD_ODO if is_child else _ROOT_ODO
    )

    steps: list[dict] = []
    state_dirty = False
    emitted_recovery = False

    if saved_role != cur_role:
        if saved_role in {"root", "child"}:
            fired = set()
            last_critical_k = 0
        state_dirty = True

    if cp_id and cp_id != saved_cp_id:
        is_fresh_compaction = has_cp_epoch or post_cp_turns <= 1
        saved_cp_id = cp_id
        state_dirty = True
        if is_fresh_compaction:
            fired = set()
            last_critical_k = 0
            emitted_recovery = True
            swarm_workers = [] if is_child else _ws.list_active_swarm_workers(payload, state_key)
            steps.append(_make_system_step(*_recovery_messages(is_child, ws_root, swarm_workers)))

    if tokens < clear_below:
        if fired or last_critical_k > 0:
            fired = set()
            last_critical_k = 0
            state_dirty = True
    else:
        approx_k = tokens // 1000
        if crit_start_k > 0:
            if last_critical_k > 0 and tokens < (crit_start_k - crit_hyst_k) * 1000:
                last_critical_k = 0
                state_dirty = True
            elif last_critical_k > crit_start_k and tokens >= crit_start_k * 1000:
                cur_bucket_k = crit_start_k + ((approx_k - crit_start_k) // crit_step_k) * crit_step_k
                if cur_bucket_k < last_critical_k and approx_k <= last_critical_k - crit_hyst_k:
                    last_critical_k = cur_bucket_k
                    state_dirty = True

        if crit_start_k > 0 and tokens >= crit_start_k * 1000:
            crit_bucket_k = crit_start_k + ((approx_k - crit_start_k) // crit_step_k) * crit_step_k
            if crit_bucket_k > last_critical_k:
                fired, last_critical_k, state_dirty = fired | set(thresholds_k), crit_bucket_k, True
                steps.append(
                    _make_system_step(*_odometer_messages(is_child, "critical", approx_k, thresholds_k, crit_start_k))
                )
        else:
            crossed = [k for k in thresholds_k if tokens >= k * 1000]
            if crossed and max(crossed) not in fired:
                if emitted_recovery and not is_child:
                    fired.add(thresholds_k[0])
                    state_dirty = True
                else:
                    fired, state_dirty = fired | set(crossed), True
                    lvl = "strong" if max(crossed) >= thresholds_k[1] else "soft"
                    steps.append(
                        _make_system_step(*_odometer_messages(is_child, lvl, approx_k, thresholds_k, crit_start_k))
                    )

    if steps:
        if not _ws.save_state(state_path, fired, last_critical_k, saved_cp_id, cur_role):
            return {}
        return {"injectSteps": steps}
    if state_dirty:
        _ws.save_state(state_path, fired, last_critical_k, saved_cp_id, cur_role)
    return {}
