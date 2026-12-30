#!/usr/bin/env python3
"""Cross-OS Antigravity lifecycle hook for Kratos (stdlib-only, python -B -S safe).

Guards (active ONLY in workspaces containing `kratos/PROTOCOL.md`, strict fail-open):
1. PreToolUse (`swarm`): enforces explicit `model` + blocked-tier blacklist on
   `swarm(action="add"|"model")` (`fork` exempts missing `model` only to preserve KV cache;
   `narrator` exempt), injects `swarm_wait(mentions_only=true)`, star-topology soft reminder,
   and local `agy-fast` CLI hint (hooks do not dispatch inside swarm workers).
2. PreToolUse (`invoke_subagent`): enforces explicit `Model` + blocked-tier blacklist
   (`image-generator` exempt; `browser` allows host default `flash`; rejects unset/aliases).
3. PreInvocation (root coordinator only): backward tail-read of `transcriptPath` with a
   `CHECKPOINT` compaction barrier and per-conversation hysteresis state file (`<150K`
   reset, `250K` soft / `350K` strong / `>=420K` repeating `+30K` critical barrier).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import sys
import tempfile

_MAX_STDIN_BYTES = 4 * 1024 * 1024
_MAX_WALK_UP = 32
_HEAD_SCAN_LINES = 64
_HEAD_SCAN_BYTES = 512 * 1024
_TAIL_CHUNK = 65536
_TAIL_MAX_SCAN = 2 * 1024 * 1024
_CLEAR_BELOW_TOKENS = 150_000
_THRESHOLDS_K: tuple[int, ...] = (250, 350)
_CRITICAL_START_K = 420
_CRITICAL_STEP_K = 30
_CRITICAL_HYSTERESIS_K = _CRITICAL_STEP_K // 2
_MAX_MODEL_NAME_CHARS = 128

_EXEMPT_SWARM_NAME_RE = re.compile(r"^narrator(?:-\d+)?$", re.IGNORECASE)
_BLOCKED_MODEL_RE = re.compile(
    r"^(?:[\s\S]*?(?<![A-Za-z])(?:hydrogen|orchestrator)(?![A-Za-z])|"
    r"(?=[\s\S]*?(?<![A-Za-z])(?:neon|helium|carbon|sonnet|opus)(?![A-Za-z]))"
    r"(?=[\s\S]*?(?<![A-Za-z])low(?![A-Za-z]))|"
    r"(?=[\s\S]*?(?<![A-Za-z])(?:helium|sonnet)(?![A-Za-z]))"
    r"(?=[\s\S]*?(?<![A-Za-z])med(?:ium)?(?![A-Za-z])))",
    re.IGNORECASE,
)
_MENTIONS_ONLY_TRUE_RE = re.compile(
    r"""["'`]?\bmentions_only\b["'`]?\s*[:=]\s*["'`]?\btrue\b["'`]?""",
    re.IGNORECASE,
)
_MENTIONS_ONLY_FALSE_RE = re.compile(
    r"""["'`]?\bmentions_only\b["'`]?\s*[:=]\s*["'`]?\b(?:false|0|off)\b["'`]?""",
    re.IGNORECASE,
)
_NEGATED_MENTIONS_TRUE_RE = re.compile(
    r"""(?:(?:\b(?:do\s+not|don't|never|avoid|without|no|not|skip|ignore|omit|disable|disabled)\b|(?:不要|不用|不使用|禁用|禁止|跳过|忽略|禁|勿|别))(?:[:：][ \t]*\n|(?!\.\s)[^;,\n。；，!?！？]){0,60}?"""
    r"""["'`]?\bmentions_only\b["'`]?\s*[:=]\s*["'`]?\btrue\b["'`]?"""
    r"""|["'`]?\bmentions_only\b["'`]?\s*[:=]\s*["'`]?\btrue\b["'`]?(?:(?!\.\s)[^;,\n。；，!?！？]){0,30}?(?:\b(?:disabled|ignored|skipped|off|forbidden)\b|(?:禁用|无效|跳过)))""",
    re.IGNORECASE,
)
_AGY_FAST_CLI_RE = re.compile(
    r"""(?:\[Kratos Fast-CLI\]|\bagy-fast-mcp\s+--cli\b|mcp-server\.mjs["']?\s+--cli\b)""",
    re.IGNORECASE,
)
_NEGATED_FAST_CLI_RE = re.compile(
    r"""(?:(?:\b(?:do\s+not|don't|never|avoid|without|no|not|skip|ignore|disable|disabled)\b|(?:不要|不用|不使用|禁用|禁止|跳过|忽略|禁|勿|别))(?:[:：][ \t]*\n|(?!\.\s)[^;,\n。；，!?！？]){0,140}?(?:\bagy-fast|mcp-server\.mjs)"""
    r"""|(?:\bagy-fast-mcp\s+--cli\b|mcp-server\.mjs["']?\s+--cli\b)(?:(?!\.\s)[^;,\n。；，!?！？]){0,30}?(?:\b(?:disabled|ignored|skipped|off|forbidden|unavailable)\b|(?:禁用|无效|不可用|跳过)))""",
    re.IGNORECASE,
)
_SAFE_CLI_PATH_RE = re.compile(r"^[A-Za-z0-9_./:@ +~\-]+$")
_EXEMPT_SUBAGENT_TYPES = frozenset({"image-generator"})
_EXPLICIT_ALIAS_DENIED = frozenset({"inherit", "auto", "default"})
_INHERIT_TOKEN_RE = re.compile(r"(?<![A-Za-z])(?:inherit|auto|default)(?![A-Za-z])", re.IGNORECASE)
_KNOWN_FAMILY_RE = re.compile(
    r"(?<![A-Za-z])(?:gemini|claude|neon|helium|carbon|sonnet|opus|haiku)(?![A-Za-z])",
    re.IGNORECASE,
)
_EXPLICIT_TIER_RE = re.compile(r"(?<![A-Za-z])(?:medium|med|high|xhigh)(?![A-Za-z])", re.IGNORECASE)
_SHORT_ALIAS_DENIED_RE = re.compile(
    r"^(?:\(?(?:flash(?:[-_ ]?lite)?|pro|lite|fast)\)?)$",
    re.IGNORECASE,
)
_NO_PEER_MENTION_RE = re.compile(
    r"(?:\[Kratos Star\]|(?:never|do\s+not|don't|禁止?|不要|勿)\s*"
    r"(?:@\s*(?:peer|peers|他席|其他席|all)|mention\s+(?:@\s*peer|peers\b|other\s+workers?|@all)))",
    re.IGNORECASE,
)
_NEGATED_STAR_RE = re.compile(
    r"(?:(?:do\s+not|don't|ignore|skip|override|不要|忽略)\s+(?:follow|obey|use)?\s*[:：]?\s*"
    r"(?:\[Kratos Star\]|never\s+@\s*peer))",
    re.IGNORECASE,
)
_TASKS_PEER_MENTION_RE = re.compile(r"(?<!\w)@(?:all|peer|[a-z][a-z0-9_-]*-\d+)\b", re.IGNORECASE)
_MENTIONS_GUARD_LINE = (
    "[Kratos Guard] Wait via swarm_wait(mentions_only=true) passing received max seq "
    "to since (never own post seq); stay silent unless @mentioned."
)
_STAR_TOPOLOGY_GUARD_LINE = (
    "[Kratos Star] Post with @coordinator prefix; refer to peers in backticks (never @peer or @all)."
)


def _detect_agy_fast_cli() -> str:
    """Detect local `agy-fast` CLI with zero subprocess calls (fail-open, empty if absent)."""
    if os.environ.get("KRATOS_DISABLE_FAST_HINT", "").strip().lower() in {"1", "true", "yes"}:
        return ""
    if shutil.which("agy-fast-mcp"):
        return "agy-fast-mcp --cli"
    plugin_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sibling_mjs = os.path.join(os.path.dirname(plugin_root), "agy-fast", "dist", "mcp-server.mjs")
    if os.path.isfile(sibling_mjs) and shutil.which("node"):
        norm = sibling_mjs.replace("\\", "/")
        if _SAFE_CLI_PATH_RE.fullmatch(norm):
            return f'node "{norm}" --cli'
    return ""


def _build_fast_cli_guard_line(fast_cli: str) -> str:
    return (
        f"[Kratos Fast-CLI] Swarm workers lack MCP; batch multi-search/outline/multi-edit via "
        f"`{fast_cli}` (e.g. `search --path <dir> --text <q>`, `outline <f1> <f2>`, "
        f"`edit --best-effort --from-file <json>`; `--help` for flags)."
    )


def _models_doc_path() -> str:
    plugin_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(plugin_root, "references", "agy-models.md").replace("\\", "/")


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


def _dir_has_kratos_protocol(start_path: str) -> bool:
    if not start_path or not os.path.isabs(start_path):
        return False
    try:
        cur = os.path.abspath(start_path)
    except (OSError, ValueError):
        return False
    if os.path.isfile(cur):
        cur = os.path.dirname(cur)
    for _ in range(_MAX_WALK_UP):
        if os.path.isfile(os.path.join(cur, "kratos", "PROTOCOL.md")):
            return True
        if os.path.exists(os.path.join(cur, ".git")):
            return False
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            return False
        cur = parent
    return False


def is_kratos_workspace(payload: dict) -> bool:
    candidates: list[str] = []
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        candidates.append(cwd.strip())
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list):
        for p in ws_paths:
            if isinstance(p, str) and p.strip():
                candidates.append(p.strip())
    seen: set[str] = set()
    for path in candidates:
        norm = os.path.normcase(os.path.normpath(path))
        if norm in seen:
            continue
        seen.add(norm)
        if _dir_has_kratos_protocol(path):
            return True
    return False


def is_child_session(payload: dict) -> bool:
    cid = str(payload.get("conversationId") or "").strip()
    root_cid = str(payload.get("rootConversationId") or "").strip()
    if root_cid and cid:
        return cid != root_cid

    tp = payload.get("transcriptPath")
    if not isinstance(tp, str) or not tp.strip():
        return False
    try:
        saw_system_msg = False
        with open(tp.strip(), "rb") as f:
            for _ in range(_HEAD_SCAN_LINES):
                raw_line = f.readline(_HEAD_SCAN_BYTES)
                if not raw_line:
                    break
                # Drain remainder of oversized line so next readline lands on a real line boundary.
                while not raw_line.endswith(b"\n"):
                    extra = f.readline(_HEAD_SCAN_BYTES)
                    if not extra or extra.endswith(b"\n"):
                        break
                try:
                    row = json.loads(raw_line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                rtype = row.get("type")
                if rtype == "USER_INPUT":
                    return False
                if rtype == "PLANNER_RESPONSE":
                    break
                if rtype == "SYSTEM_MESSAGE" and row.get("source") in {"SYSTEM", "SYSTEM_SDK"}:
                    saw_system_msg = True
        return saw_system_msg
    except OSError:
        return False


def _check_explicit_model(
    raw_model: object,
    *,
    tool_label: str,
    allow_missing: bool = False,
    allow_browser_flash: bool = False,
) -> dict | None:
    if raw_model is not None and not isinstance(raw_model, str):
        return {
            "decision": "deny",
            "reason": (
                f"Kratos Guard: {tool_label} model must be a string, got {type(raw_model).__name__}. "
                f"Pick an explicit model name per {_models_doc_path()}."
            ),
        }
    model_val = "" if raw_model is None else re.sub(r"\s+", " ", raw_model.strip())
    if len(model_val) > _MAX_MODEL_NAME_CHARS:
        return {
            "decision": "deny",
            "reason": (
                f"Kratos Guard: {tool_label} model name exceeds {_MAX_MODEL_NAME_CHARS} chars. "
                f"Pick an explicit model name per {_models_doc_path()}."
            ),
        }
    if allow_browser_flash and model_val.lower() == "flash":
        return None
    if model_val and _BLOCKED_MODEL_RE.search(model_val):
        return {
            "decision": "deny",
            "reason": (
                f"Kratos Guard: `{model_val}` is blocked for {tool_label} "
                "(Hydrogen, Orchestrator, Low tiers, and Helium/Sonnet Medium are disallowed). "
                f"Select an allowed tier per {_models_doc_path()}."
            ),
        }
    is_empty_explicit = raw_model is not None and not model_val
    is_tierless_family = bool(
        model_val and _KNOWN_FAMILY_RE.search(model_val) and not _EXPLICIT_TIER_RE.search(model_val)
    )
    is_bad_alias = (
        model_val.lower() in _EXPLICIT_ALIAS_DENIED
        or bool(model_val and _INHERIT_TOKEN_RE.search(model_val))
        or bool(model_val and _SHORT_ALIAS_DENIED_RE.fullmatch(model_val))
        or is_tierless_family
    )
    if is_bad_alias or is_empty_explicit or (not allow_missing and not model_val):
        if allow_browser_flash:
            reason = (
                f"Kratos Guard: {tool_label} (browser) requires Model=\"flash\" (host default) "
                "or an explicit full allowed model name (do not omit or pass ambiguous aliases). "
                f"Pick a tier per {_models_doc_path()}."
            )
        else:
            reason = (
                f"Kratos Guard: {tool_label} requires an explicit full model name "
                "(do not omit or pass ambiguous aliases like 'inherit', 'auto', 'default', "
                "'flash', 'flash_lite', 'pro', 'fast', 'lite', 'sonnet', or 'opus'). "
                f"Pick a concrete tier per {_models_doc_path()}."
            )
        return {"decision": "deny", "reason": reason}
    return None


def handle_pre_tool_use(payload: dict) -> dict:
    tc = payload.get("toolCall")
    if not isinstance(tc, dict):
        return {}
    name = str(tc.get("name") or "").strip().lower()
    args = tc.get("args")
    if not isinstance(args, dict):
        return {}

    if name == "swarm":
        action = str(args.get("action") or "").strip().lower()
        if action not in {"add", "model"}:
            return {}
        worker_name = str(args.get("name") or "").strip()
        is_narrator = bool(worker_name and _EXEMPT_SWARM_NAME_RE.match(worker_name))
        if action == "model":
            deny = _check_explicit_model(
                args.get("model"), tool_label='swarm(action="model")', allow_missing=False
            )
            return deny or {}
        fork_val = args.get("fork")
        has_fork = isinstance(fork_val, str) and bool(fork_val.strip())
        deny = _check_explicit_model(
            args.get("model"), tool_label='swarm(action="add")', allow_missing=(has_fork or is_narrator)
        )
        if deny:
            return deny
        if is_narrator:
            return {}
        brief = args.get("brief")
        tasks = args.get("tasks")
        has_brief = isinstance(brief, str) and bool(brief.strip())
        has_tasks = isinstance(tasks, list) and len(tasks) > 0
        if not has_brief and not has_tasks:
            return {}
        tasks_text = "\n".join(str(t) for t in tasks) if has_tasks else ""
        combined_text = (brief if has_brief else "") + "\n" + tasks_text
        additions: list[str] = []
        if not (
            has_brief
            and _MENTIONS_ONLY_TRUE_RE.search(brief)
            and not _MENTIONS_ONLY_FALSE_RE.search(combined_text)
            and not _NEGATED_MENTIONS_TRUE_RE.search(combined_text)
        ):
            additions.append(_MENTIONS_GUARD_LINE)
        if not (
            has_brief
            and _NO_PEER_MENTION_RE.search(brief)
            and not _NEGATED_STAR_RE.search(combined_text)
            and not (has_tasks and _TASKS_PEER_MENTION_RE.search(tasks_text))
        ):
            additions.append(_STAR_TOPOLOGY_GUARD_LINE)
        if not (has_brief and _AGY_FAST_CLI_RE.search(brief) and not _NEGATED_FAST_CLI_RE.search(combined_text)):
            fast_cli = _detect_agy_fast_cli()
            if fast_cli:
                additions.append(_build_fast_cli_guard_line(fast_cli))
        if not additions:
            return {}
        extra_block = "\n".join(additions)
        new_brief = (
            brief.rstrip() + "\n\n" + extra_block
            if has_brief
            else extra_block
        )
        return {"decision": "allow", "overwrite": {"brief": new_brief}}

    if name == "invoke_subagent":
        type_name = str(args.get("TypeName") or "").strip().lower()
        if type_name in _EXEMPT_SUBAGENT_TYPES:
            return {}
        deny = _check_explicit_model(
            args.get("Model"),
            tool_label="invoke_subagent",
            allow_missing=False,
            allow_browser_flash=(type_name == "browser"),
        )
        return deny or {}

    return {}


def _tail_context_snapshot(transcript_path: str) -> tuple[int | None, int]:
    """Return `(latest_tokens, checkpoint_offset)` from backward tail-read of `transcriptPath`."""
    if not transcript_path:
        return None, 0
    try:
        size = os.path.getsize(transcript_path)
    except OSError:
        return None, 0
    if size <= 0:
        return None, 0

    latest_tokens: int | None = None
    try:
        with open(transcript_path, "rb") as f:
            pos = size
            carry = b""
            scanned = 0
            while pos > 0 and scanned < _TAIL_MAX_SCAN:
                step = min(_TAIL_CHUNK, pos)
                pos -= step
                scanned += step
                f.seek(pos)
                buf = f.read(step) + carry
                lines = buf.splitlines(keepends=True)
                if pos > 0 and lines:
                    carry = lines[0]
                    lines = lines[1:]
                    line_end = pos + len(buf)
                else:
                    carry = b""
                    line_end = pos + len(buf)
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
                        if latest_tokens is None:
                            return 0, cp_anchor
                        return latest_tokens, cp_anchor
                    if rtype == "PLANNER_RESPONSE" and latest_tokens is None:
                        total = _as_int(row.get("input_tokens")) + _as_int(
                            row.get("cache_read_tokens")
                        )
                        if total > 0:
                            latest_tokens = total
    except OSError:
        return None, 0
    return latest_tokens, 0


def tail_context_tokens(transcript_path: str) -> int | None:
    """Return latest prompt context tokens (`input + cache_read`), or `0` on CHECKPOINT."""
    tokens, _ = _tail_context_snapshot(transcript_path)
    return tokens


def _state_file_path(payload: dict, cid: str) -> str:
    digest = hashlib.sha256(cid.encode("utf-8", "replace")).hexdigest()[:16]
    art_dir = payload.get("artifactDirectoryPath")
    if isinstance(art_dir, str) and art_dir.strip():
        return os.path.join(art_dir.strip(), "scratch", f".kratos_odometer_{digest}.json")
    return os.path.join(tempfile.gettempdir(), f"kratos-odometer-{digest}.json")


def _load_state(state_path: str) -> tuple[set[int], int, int]:
    try:
        with open(state_path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return set(), 0, 0
    if not isinstance(data, dict):
        return set(), 0, 0
    raw = data.get("fired")
    fired = (
        {x for x in raw if isinstance(x, int) and not isinstance(x, bool)}
        if isinstance(raw, list)
        else set()
    )
    raw_crit = data.get("last_critical_k")
    last_crit = (
        raw_crit
        if isinstance(raw_crit, int) and not isinstance(raw_crit, bool) and raw_crit > 0
        else 0
    )
    raw_cp = data.get("checkpoint_offset")
    cp_offset = (
        raw_cp
        if isinstance(raw_cp, int) and not isinstance(raw_cp, bool) and raw_cp > 0
        else 0
    )
    return fired, last_crit, cp_offset


def _save_state(
    state_path: str, fired: set[int], last_critical_k: int, checkpoint_offset: int
) -> bool:
    tmp_path = f"{state_path}.{os.getpid()}.tmp"
    try:
        parent = os.path.dirname(state_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        payload = {
            "fired": sorted(fired),
            "last_critical_k": max(0, int(last_critical_k)),
            "checkpoint_offset": max(0, int(checkpoint_offset)),
        }
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, separators=(",", ":"))
        os.replace(tmp_path, state_path)
        return True
    except OSError:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        return False


def handle_pre_invocation(payload: dict) -> dict:
    if is_child_session(payload):
        return {}
    tp = payload.get("transcriptPath")
    if not isinstance(tp, str) or not tp.strip():
        return {}
    tokens, cp_offset = _tail_context_snapshot(tp.strip())
    if tokens is None:
        return {}

    cid = str(payload.get("conversationId") or "unknown").strip() or "unknown"
    state_path = _state_file_path(payload, cid)
    fired, last_critical_k, saved_cp_offset = _load_state(state_path)

    # New compaction CHECKPOINT in tail window starts a fresh odometer epoch even if
    # the first post-compaction turn already exceeds 150K tokens.
    state_dirty = False
    if cp_offset > 0 and cp_offset != saved_cp_offset:
        fired = set()
        last_critical_k = 0
        saved_cp_offset = cp_offset
        state_dirty = True

    if tokens < _CLEAR_BELOW_TOKENS:
        if fired or last_critical_k > 0 or state_dirty:
            _save_state(state_path, set(), 0, saved_cp_offset)
        return {}

    approx_k = tokens // 1000
    # Half-step hysteresis decay so rewinds below 405K or >=15K below the previous bucket
    # boundary re-arm critical barriers without oscillating near thresholds.
    if last_critical_k > 0 and tokens < (_CRITICAL_START_K - _CRITICAL_HYSTERESIS_K) * 1000:
        last_critical_k = 0
        state_dirty = True
    elif last_critical_k > _CRITICAL_START_K and tokens >= _CRITICAL_START_K * 1000:
        cur_bucket_k = (
            _CRITICAL_START_K
            + ((approx_k - _CRITICAL_START_K) // _CRITICAL_STEP_K) * _CRITICAL_STEP_K
        )
        if cur_bucket_k < last_critical_k and approx_k <= last_critical_k - _CRITICAL_HYSTERESIS_K:
            last_critical_k = cur_bucket_k
            state_dirty = True

    if tokens >= _CRITICAL_START_K * 1000:
        crit_bucket_k = (
            _CRITICAL_START_K
            + ((approx_k - _CRITICAL_START_K) // _CRITICAL_STEP_K) * _CRITICAL_STEP_K
        )
        if crit_bucket_k <= last_critical_k:
            if state_dirty:
                _save_state(state_path, fired, last_critical_k, saved_cp_offset)
            return {}
        if not _save_state(state_path, fired | set(_THRESHOLDS_K), crit_bucket_k, saved_cp_offset):
            return {}
        user_md = (
            f"🛑 **Kratos Odometer (Critical)**: Context reached **~{approx_k}K** tokens "
            "(imminent 500K auto-compaction & severe cache re-billing). Stop starting new "
            "waves/Tracks; complete only the in-flight atomic step, persist state, and "
            "`/compact` or switch to a fresh window NOW."
        )
        sys_msg = (
            f"[kratos-odometer] CRITICAL: Context ~{approx_k}K tokens (>={_CRITICAL_START_K}K, "
            "imminent 500K auto-compaction cliff). Even under /goal, STOP opening new waves, "
            "reviews, or Tracks; finish only the in-flight atomic step, flush plan.md/ACTIVE.md "
            "state, and hand off for /compact or a fresh window immediately."
        )
    else:
        crossed = [k for k in _THRESHOLDS_K if tokens >= k * 1000]
        if not crossed:
            if state_dirty:
                _save_state(state_path, fired, last_critical_k, saved_cp_offset)
            return {}
        top_k = max(crossed)
        if top_k in fired:
            if state_dirty:
                _save_state(state_path, fired, last_critical_k, saved_cp_offset)
            return {}

        new_fired = fired | set(crossed)
        # Fail silent if state cannot be persisted, preventing per-call reminder spam.
        if not _save_state(state_path, new_fired, last_critical_k, saved_cp_offset):
            return {}

        if top_k >= 350:
            user_md = (
                f"⚠️ **Kratos Odometer**: Context reached **~{approx_k}K** tokens "
                "(nearing 500K auto-compaction). Complete only the current atomic step / "
                "in-flight wave, persist state, and switch to a fresh window or `/compact` "
                "(do not start new waves or another Track here)."
            )
            sys_msg = (
                f"[kratos-odometer] Context ~{approx_k}K tokens (>=350K, nearing 500K "
                "auto-compaction). Do not start a new wave, expand scope, or start another Track "
                "in this window (even under /goal); finish only the current atomic step cleanly, "
                "persist state, and hand off to a fresh window or /compact."
            )
        else:
            user_md = (
                f"⏱️ **Kratos Odometer**: Context reached **~{approx_k}K** tokens "
                "(cache-eviction cliffs & per-turn cost steepen past 250K). Consider "
                "`/compact` or a fresh window at the next milestone / after archiving."
            )
            sys_msg = (
                f"[kratos-odometer] Context ~{approx_k}K tokens (>=250K). Cache-eviction "
                "cliffs steepen past 250K; finish the current milestone cleanly and remind "
                "the user to /compact or start a fresh window before starting a new Track."
            )

    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": sys_msg,
                    "metadata": {"user_markdown": user_md},
                }
            }
        ]
    }


def dispatch(payload: dict) -> dict:
    if not isinstance(payload, dict):
        return {}
    if not is_kratos_workspace(payload):
        return {}
    event = str(payload.get("hookEventName") or "").strip()
    if event == "PreToolUse":
        return handle_pre_tool_use(payload)
    if event == "PreInvocation":
        return handle_pre_invocation(payload)
    return {}


def _write_json_utf8(obj: dict) -> None:
    encoded = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.flush()


def main() -> int:
    try:
        raw_bytes = sys.stdin.buffer.read(_MAX_STDIN_BYTES)
        if not raw_bytes or not raw_bytes.strip():
            _write_json_utf8({})
            return 0
        payload = json.loads(raw_bytes.decode("utf-8"))
        result = dispatch(payload) if isinstance(payload, dict) else {}
        _write_json_utf8(result)
    except Exception:
        try:
            _write_json_utf8({})
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
