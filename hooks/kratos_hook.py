#!/usr/bin/env python3
"""Cross-OS Antigravity lifecycle hook for Kratos (stdlib-only, python -B -S safe).

Guards (active ONLY in workspaces containing `kratos/PROTOCOL.md`, strict fail-open):
1. PreToolUse (`swarm`): enforces explicit `model` + blocked-tier blacklist on
   `swarm(action="add"|"model")` (`fork` exempts missing `model` only to preserve KV cache;
   `narrator` exempt), injects `swarm_wait(mentions_only=true)`, star-topology reminder,
   `2-Fix` stop-loss guard, and local `agy-fast` CLI hint (plugin hooks do not dispatch
   inside swarm workers).
2. PreToolUse (`invoke_subagent`): enforces explicit `Model` + blocked-tier blacklist
   (`image-generator` exempt; `browser` allows host default `flash`; rejects unset/aliases).
3. PreInvocation (Root & `invoke_subagent` Child): backward tail-read of `transcriptPath`
   with idempotent `CHECKPOINT` compaction cold-reload (`[kratos-recovery]`) and per-session
   hysteresis odometer (Root: `<150K` reset, `250K`/`350K`/`>=420K` `+30K`; Child: `<110K`
   reset, `180K` soft / `240K` hard yield / `>=280K` `+30K`).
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
_TAIL_MAX_SCAN = 4 * 1024 * 1024
_ROOT_ODO: tuple[int, tuple[int, int], int, int, int] = (150_000, (250, 350), 420, 30, 15)
_CHILD_ODO: tuple[int, tuple[int, int], int, int, int] = (110_000, (180, 240), 280, 30, 15)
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
    r"""["'`]?(?<![A-Za-z0-9_-])mentions_only(?![A-Za-z0-9_-])["'`]?\s*[:=]\s*["'`]?(?<![A-Za-z0-9_-])true(?![A-Za-z0-9_-])["'`]?""",
    re.IGNORECASE,
)
_MENTIONS_ONLY_FALSE_RE = re.compile(
    r"""["'`]?(?<![A-Za-z0-9_-])mentions_only(?![A-Za-z0-9_-])["'`]?\s*[:=]\s*["'`]?(?<![A-Za-z0-9_-])(?:false|0|off)(?![A-Za-z0-9_-])["'`]?""",
    re.IGNORECASE,
)
_NEGATED_MENTIONS_TRUE_RE = re.compile(
    r"""(?:(?:\b(?:do\s+not|don't|never|avoid|without|no|not|skip|ignore|omit|disable|disabled)\b|(?:不要|不用|不使用|禁用|禁止|跳过|忽略|禁|勿|别))(?:[:：][ \t]*\n|(?!\.\s)[^;,\n。；，!?！？]){0,60}?"""
    r"""["'`]?(?<![A-Za-z0-9_-])mentions_only(?![A-Za-z0-9_-])["'`]?\s*[:=]\s*["'`]?(?<![A-Za-z0-9_-])true(?![A-Za-z0-9_-])["'`]?"""
    r"""|["'`]?(?<![A-Za-z0-9_-])mentions_only(?![A-Za-z0-9_-])["'`]?\s*[:=]\s*["'`]?(?<![A-Za-z0-9_-])true(?![A-Za-z0-9_-])["'`]?(?:(?!\.\s)[^;,\n。；，!?！？]){0,30}?(?:\b(?:disabled|ignored|skipped|off|forbidden)\b|(?:禁用|无效|跳过)))""",
    re.IGNORECASE,
)
_AGY_FAST_CLI_RE = re.compile(
    r"""(?:\[Kratos Fast-CLI\]|(?<![A-Za-z0-9_-])agy-fast-mcp\s+--cli(?![A-Za-z0-9_-])|mcp-server\.mjs["']?\s+--cli(?![A-Za-z0-9_-]))""",
    re.IGNORECASE,
)
_NEGATED_FAST_CLI_RE = re.compile(
    r"""(?:(?:\b(?:do\s+not|don't|never|avoid|without|no|not|skip|ignore|disable|disabled)\b|(?:不要|不用|不使用|禁用|禁止|跳过|忽略|禁|勿|别))(?:[:：][ \t]*\n|(?!\.\s)[^;,\n。；，!?！？]){0,140}?(?:(?<![A-Za-z0-9_-])agy-fast|mcp-server\.mjs)"""
    r"""|(?:(?<![A-Za-z0-9_-])agy-fast-mcp\s+--cli(?![A-Za-z0-9_-])|mcp-server\.mjs["']?\s+--cli(?![A-Za-z0-9_-]))(?:(?!\.\s)[^;,\n。；，!?！？]){0,30}?(?:\b(?:disabled|ignored|skipped|off|forbidden|unavailable)\b|(?:禁用|无效|不可用|跳过)))""",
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
    r"(?:(?:\b(?:do\s+not|don't|ignore|skip|override)\b\s+(?:(?:follow|obey|use)(?:\s*[:：]\s*|\s+)|[:：]\s*)?|"
    r"(?:不要|忽略)\s*(?:[:：]\s*)?)(?:\[Kratos Star\]|never\s+@\s*peer))",
    re.IGNORECASE,
)
_TASKS_PEER_MENTION_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])@(?:all|peer|[a-z][a-z0-9_-]*-\d+)(?![A-Za-z0-9_-])",
    re.IGNORECASE,
)
_STOP_LOSS_RE = re.compile(
    r"(?:\[Kratos Stop-Loss\]|"
    r"(?:(?<![A-Za-z0-9_-])2-fix(?![A-Za-z0-9_-])|2\s+failed\s+fix\s+rounds|same\s+error\s+twice|"
    r"同错连卡\s*2\s*轮|连修\s*2\s*轮)"
    r"(?:(?!\b(?:not|never|don't|do\s+not|without|skip|ignore)\b|不要|不用|勿|别|无需|忽略|跳过)[^\n]){0,80}?"
    r"(?:(?-i:(?<![A-Za-z0-9_-])BLOCKED(?![A-Za-z0-9_-]))|stop\s+patching|停报|停堆补丁))",
    re.IGNORECASE,
)
_PRE_TRIGGER_NEG_RE = re.compile(
    r"(?:\b(?:do\s+not|don't|never|not|skip|ignore|override|disable)\b|不要|不用|不使用|勿|别|无需|忽略|跳过|无视|禁止?|禁用|不得)",
    re.IGNORECASE,
)
_NEGATED_STOP_LOSS_RE = re.compile(
    r"(?:(?:\b(?:do\s+not|don't|never|not|ignore|skip|override|disable)\b\s+"
    r"(?:(?:follow|obey|use|apply|stop)\s+)?(?:(?:the|this|that)\s+)?|"
    r"(?:不要|不用|不使用|勿|别|忽略|跳过|无视|禁用|禁止)\s*(?:(?:遵守|遵循|执行|套用|使用)\s*)?)"
    r"(?:[:：]\s*)?(?:\[Kratos Stop-Loss\]|(?<![A-Za-z0-9_-])2-fix(?![A-Za-z0-9_-])|stop-loss|stop\s+patching|停报|停堆补丁)"
    r"|(?:\b(?:do\s+not|don't|never|not|skip|ignore)\b\s+(?:report|post|emit|trigger)\s+)(?-i:(?<![A-Za-z0-9_-])BLOCKED(?![A-Za-z0-9_-])))",
    re.IGNORECASE,
)
_WIP_COMMIT_RE = re.compile(
    r"""(?<![A-Za-z0-9_-])["'`]?wip\s*:?["'`]?\s*(?:commits?|提交)""",
    re.IGNORECASE,
)
_WIP_PROHIBIT_RE = re.compile(
    r"(?:\b(?:never|not|no|don't|do\s+not|forbid|forbidden|prohibited|disallowed|avoid|without|instead\s+of|rather\s+than)\b|禁止?|不要|不用|勿|别|而非|而不是)",
    re.IGNORECASE,
)
_WIP_ALLOW_RE = re.compile(
    r"(?:\b(?:ok|allowed|fine|create|creating|make|making|save|saving|add|adding|use|using|allow|allowing|as\s+a)\b|"
    r"允许|创建|保留|打|提交)",
    re.IGNORECASE,
)
_CLAUSE_SPLIT_RE = re.compile(
    r"(?:\n|[;；。,，]|\.\s+|\b(?:but|instead(?!\s+of\b)|except|unless|however)\b|但是?|而是)",
    re.IGNORECASE,
)
_MAX_OVERSIZED_SCAN_BYTES = 32 * 1024 * 1024
_RAW_USER_INPUT_RE = re.compile(rb'"type"\s*:\s*"USER_INPUT"')
_RAW_PLANNER_RE = re.compile(rb'"type"\s*:\s*"PLANNER_RESPONSE"')
_RAW_SYSTEM_MSG_RE = re.compile(rb'"type"\s*:\s*"SYSTEM_MESSAGE"')
_RAW_SYSTEM_SRC_RE = re.compile(rb'"source"\s*:\s*"SYSTEM(?:_SDK)?"')
_MENTIONS_GUARD_LINE = (
    "[Kratos Guard] Wait via swarm_wait(mentions_only=true) passing received max seq "
    "to since (never own post seq); stay silent unless @mentioned."
)
_STAR_TOPOLOGY_GUARD_LINE = (
    "[Kratos Star] Post with @coordinator prefix; refer to peers in backticks (never @peer or @all)."
)
_STOP_LOSS_GUARD_LINE = (
    "[Kratos Stop-Loss] After 2 failed fix rounds on the same error -> stop patching, "
    "post BLOCKED with minimal repro (no new commit; never create wip: commits or expand scope)."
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


def _kratos_ctl_path() -> str:
    plugin_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(plugin_root, "scripts", "kratos_ctl.py").replace("\\", "/")


def _clause_bounds(text: str, start: int, end: int) -> tuple[str, str]:
    c_start = max(0, start - 96)
    for sep in _CLAUSE_SPLIT_RE.finditer(text, c_start, start):
        c_start = sep.end()
    c_end = min(len(text), end + 40)
    nxt = _CLAUSE_SPLIT_RE.search(text, end, c_end)
    if nxt:
        c_end = nxt.start()
    return text[c_start:start], text[end:c_end]


def _has_wip_commit_smuggling(text: str) -> bool:
    for m in _WIP_COMMIT_RE.finditer(text):
        before, after = _clause_bounds(text, m.start(), m.end())
        if _WIP_PROHIBIT_RE.search(before) or _WIP_PROHIBIT_RE.search(after):
            continue
        if _WIP_ALLOW_RE.search(before) or _WIP_ALLOW_RE.search(after):
            return True
    return False


def _has_compliant_stop_loss(brief: str, combined_text: str) -> bool:
    if _NEGATED_STOP_LOSS_RE.search(combined_text) or _has_wip_commit_smuggling(combined_text):
        return False
    for m in _STOP_LOSS_RE.finditer(brief):
        before, _ = _clause_bounds(brief, m.start(), m.end())
        if not _PRE_TRIGGER_NEG_RE.search(before):
            return True
    return False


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
                # Stream oversized lines with 64B overlap so >512KB USER_INPUT at any offset classifies as Root.
                if not raw_line.endswith(b"\n"):
                    if _RAW_USER_INPUT_RE.search(raw_line):
                        return False
                    hit_planner = bool(_RAW_PLANNER_RE.search(raw_line))
                    hit_sys_type = bool(_RAW_SYSTEM_MSG_RE.search(raw_line))
                    hit_sys_src = bool(_RAW_SYSTEM_SRC_RE.search(raw_line))
                    prev_tail, drained = raw_line[-64:], len(raw_line)
                    while drained < _MAX_OVERSIZED_SCAN_BYTES:
                        extra = f.readline(_HEAD_SCAN_BYTES)
                        if not extra:
                            break
                        drained += len(extra)
                        win = prev_tail + extra
                        if _RAW_USER_INPUT_RE.search(win):
                            return False
                        hit_planner = hit_planner or bool(_RAW_PLANNER_RE.search(win))
                        hit_sys_type = hit_sys_type or bool(_RAW_SYSTEM_MSG_RE.search(win))
                        hit_sys_src = hit_sys_src or bool(_RAW_SYSTEM_SRC_RE.search(win))
                        prev_tail = extra[-64:]
                        if extra.endswith(b"\n"):
                            break
                    if hit_sys_type and hit_sys_src:
                        saw_system_msg = True
                    if hit_planner:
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
            "reason": f"Kratos Guard: {tool_label} model must be a string, got {type(raw_model).__name__}. Pick an explicit model name per {_models_doc_path()}.",
        }
    model_val = "" if raw_model is None else re.sub(r"\s+", " ", raw_model.strip())
    if len(model_val) > _MAX_MODEL_NAME_CHARS:
        return {
            "decision": "deny",
            "reason": f"Kratos Guard: {tool_label} model name exceeds {_MAX_MODEL_NAME_CHARS} chars. Pick an explicit model name per {_models_doc_path()}.",
        }
    if allow_browser_flash and model_val.lower() == "flash":
        return None
    if model_val and _BLOCKED_MODEL_RE.search(model_val):
        return {
            "decision": "deny",
            "reason": f"Kratos Guard: `{model_val}` is blocked for {tool_label} (Hydrogen, Orchestrator, Low tiers, and Helium/Sonnet Medium are disallowed). Select an allowed tier per {_models_doc_path()}.",
        }
    is_empty_explicit = raw_model is not None and not model_val
    is_tierless_family = bool(model_val and _KNOWN_FAMILY_RE.search(model_val) and not _EXPLICIT_TIER_RE.search(model_val))
    is_bad_alias = (
        model_val.lower() in _EXPLICIT_ALIAS_DENIED
        or bool(model_val and _INHERIT_TOKEN_RE.search(model_val))
        or bool(model_val and _SHORT_ALIAS_DENIED_RE.fullmatch(model_val))
        or is_tierless_family
    )
    if is_bad_alias or is_empty_explicit or (not allow_missing and not model_val):
        reason = (
            f'Kratos Guard: {tool_label} (browser) requires Model="flash" (host default) or an explicit full allowed model name (do not omit or pass ambiguous aliases). Pick a tier per {_models_doc_path()}.'
            if allow_browser_flash
            else f"Kratos Guard: {tool_label} requires an explicit full model name (do not omit or pass ambiguous aliases like 'inherit', 'auto', 'default', 'flash', 'flash_lite', 'pro', 'fast', 'lite', 'sonnet', or 'opus'). Pick a concrete tier per {_models_doc_path()}."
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
        if not (has_brief and _has_compliant_stop_loss(brief, combined_text)):
            additions.append(_STOP_LOSS_GUARD_LINE)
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


def _tail_context_snapshot(transcript_path: str) -> tuple[int | None, str, int]:
    """Return `(latest_tokens, checkpoint_id, post_cp_turns)` from backward tail-read."""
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
                        cp_sig = hashlib.sha256(raw).hexdigest()[:12]
                        cp_id = f"{cp_anchor}:{cp_sig}"
                        if latest_tokens is None:
                            return 0, cp_id, post_cp_turns
                        return latest_tokens, cp_id, post_cp_turns
                    if rtype == "PLANNER_RESPONSE":
                        total = _as_int(row.get("input_tokens")) + _as_int(
                            row.get("cache_read_tokens")
                        )
                        if total > 0:
                            post_cp_turns += 1
                            if latest_tokens is None:
                                latest_tokens = total
    except OSError:
        return None, "", 0
    return latest_tokens, "", post_cp_turns


def tail_context_tokens(transcript_path: str) -> int | None:
    """Return latest prompt context tokens (`input + cache_read`), or `0` on CHECKPOINT."""
    tokens, _, _ = _tail_context_snapshot(transcript_path)
    return tokens


def _state_file_path(payload: dict, state_key: str) -> str:
    digest = hashlib.sha256(state_key.encode("utf-8", "replace")).hexdigest()[:16]
    art_dir = payload.get("artifactDirectoryPath")
    if isinstance(art_dir, str) and art_dir.strip():
        return os.path.join(art_dir.strip(), "scratch", f".kratos_odometer_{digest}.json")
    return os.path.join(tempfile.gettempdir(), f"kratos-odometer-{digest}.json")


def _load_state(state_path: str) -> tuple[set[int], int, str, str]:
    try:
        with open(state_path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return set(), 0, "", ""
    if not isinstance(data, dict):
        return set(), 0, "", ""
    raw = data.get("fired")
    fired = {x for x in raw if isinstance(x, int) and not isinstance(x, bool)} if isinstance(raw, list) else set()
    raw_crit = data.get("last_critical_k")
    last_crit = raw_crit if isinstance(raw_crit, int) and not isinstance(raw_crit, bool) and raw_crit > 0 else 0
    raw_cp_id = data.get("checkpoint_id")
    if isinstance(raw_cp_id, str) and raw_cp_id.strip():
        cp_id = raw_cp_id.strip()
    else:
        raw_cp = data.get("checkpoint_offset")
        cp_id = str(raw_cp) if isinstance(raw_cp, int) and not isinstance(raw_cp, bool) and raw_cp > 0 else ""
    raw_role = data.get("role")
    role = raw_role.strip() if isinstance(raw_role, str) and raw_role.strip() in {"root", "child"} else ""
    return fired, last_crit, cp_id, role


def _save_state(
    state_path: str, fired: set[int], last_critical_k: int, checkpoint_id: str, role: str
) -> bool:
    tmp_path = f"{state_path}.{os.getpid()}.tmp"
    try:
        parent = os.path.dirname(state_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        payload = {
            "fired": sorted(fired),
            "last_critical_k": max(0, int(last_critical_k)),
            "checkpoint_id": str(checkpoint_id or ""),
            "role": role,
        }
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, separators=(",", ":"))
        os.replace(tmp_path, state_path)
        return True
    except OSError:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        return False


def _make_system_step(sys_msg: str, user_md: str) -> dict:
    return {"systemMessage": {"systemMessage": sys_msg, "metadata": {"user_markdown": user_md}}}


def _odometer_messages(
    is_child: bool, level: str, approx_k: int, thresholds_k: tuple[int, int], crit_start_k: int
) -> tuple[str, str]:
    soft_k, strong_k = thresholds_k
    if is_child:
        ctl_path = _kratos_ctl_path()
        salvage_cmd = (
            f'python -B "{ctl_path}" salvage --repo . --track <track_id> '
            "(add --locks-from-plan <plan.md> if locked)"
        )
        if level == "critical":
            return (
                f"[kratos-odometer] CHILD CRITICAL (~{approx_k}K >= {crit_start_k}K): Context "
                "dangerously high. Abort work immediately. If read-only or tree is clean, touch "
                "nothing and return your concise findings/handoff. If uncommitted code exists, "
                f"NEVER create wip: commits; run `{salvage_cmd}` and return your handoff receipt "
                "(BASE_HEAD, PATCH path, checks, remaining items) NOW.",
                f"🛑 **Kratos Child Odometer (Critical)**: Subagent context reached **~{approx_k}K** "
                "tokens. Abort work immediately; leave read-only/clean tree untouched or salvage "
                "uncommitted edits via `kratos_ctl.py salvage` (no `wip:` commits) and return NOW.",
            )
        if level == "strong":
            return (
                f"[kratos-odometer] CHILD HARD YIELD (~{approx_k}K >= {strong_k}K): STOP new "
                "exploration/edits immediately. If read-only or tree is clean, touch nothing and "
                "return your concise findings/handoff. If uncommitted code exists, NEVER create "
                f"wip: commits; run `{salvage_cmd}` and return a <=10-line receipt (BASE_HEAD, "
                "PATCH path, checks, remaining items) and stop.",
                f"⚠️ **Kratos Child Odometer (Hard Yield)**: Subagent context reached **~{approx_k}K** "
                "tokens. Stop new edits/exploration; leave read-only/clean tree untouched or run "
                "`kratos_ctl.py salvage` (no `wip:` commits) and return handoff receipt NOW.",
            )
        return (
            f"[kratos-odometer] CHILD SOFT (~{approx_k}K >= {soft_k}K): Finish only the current "
            "atomic Milestone/task cleanly and return your concise findings/receipt (for coding "
            "tasks: <=10 lines with SHA, files, checks, next anchor). Do NOT start another "
            "Milestone or expand scope.",
            f"⏱️ **Kratos Child Odometer**: Subagent context reached **~{approx_k}K** tokens. "
            "Finish only the current atomic Milestone/task cleanly and return a compact receipt "
            "(do not start another Milestone).",
        )
    if level == "critical":
        return (
            f"[kratos-odometer] CRITICAL: Context ~{approx_k}K tokens (>={crit_start_k}K, "
            "imminent 500K auto-compaction cliff). Even under /goal, STOP opening new waves, "
            "reviews, or Tracks; finish only the in-flight atomic step, flush plan.md/ACTIVE.md "
            "(and `.work/morning-digest.md` if running unattended /goal), and hand off for "
            "/compact or a fresh window immediately.",
            f"🛑 **Kratos Odometer (Critical)**: Context reached **~{approx_k}K** tokens "
            "(imminent 500K auto-compaction & severe cache re-billing). Stop starting new "
            "waves/Tracks; complete only the in-flight atomic step, persist state, and "
            "`/compact` or switch to a fresh window NOW.",
        )
    if level == "strong":
        return (
            f"[kratos-odometer] Context ~{approx_k}K tokens (>={strong_k}K, nearing 500K "
            "auto-compaction). Do not start a new wave, expand scope, or start another Track "
            "in this window (even under /goal); finish only the current atomic step cleanly, "
            "persist state (and flush `.work/morning-digest.md` if running unattended /goal), "
            "and hand off to a fresh window or /compact.",
            f"⚠️ **Kratos Odometer**: Context reached **~{approx_k}K** tokens "
            "(nearing 500K auto-compaction). Complete only the current atomic step / "
            "in-flight wave, persist state, and switch to a fresh window or `/compact` "
            "(do not start new waves or another Track here).",
        )
    return (
        f"[kratos-odometer] Context ~{approx_k}K tokens (>={soft_k}K). Cache-eviction "
        "cliffs steepen past 250K; finish the current milestone cleanly and remind "
        "the user to /compact or start a fresh window before starting a new Track.",
        f"⏱️ **Kratos Odometer**: Context reached **~{approx_k}K** tokens "
        "(cache-eviction cliffs & per-turn cost steepen past 250K). Consider "
        "`/compact` or a fresh window at the next milestone / after archiving.",
    )


def handle_pre_invocation(payload: dict) -> dict:
    tp = payload.get("transcriptPath")
    if not isinstance(tp, str) or not tp.strip():
        return {}
    tp_clean = tp.strip()
    tokens, cp_id, post_cp_turns = _tail_context_snapshot(tp_clean)
    if tokens is None:
        return {}

    is_child = is_child_session(payload)
    cur_role = "child" if is_child else "root"
    clear_below, thresholds_k, crit_start_k, crit_step_k, crit_hyst_k = (
        _CHILD_ODO if is_child else _ROOT_ODO
    )
    raw_cid = str(payload.get("conversationId") or "").strip()
    state_key = raw_cid if raw_cid else f"tp:{os.path.normcase(os.path.abspath(tp_clean))}"
    state_path = _state_file_path(payload, state_key)
    fired, last_critical_k, saved_cp_id, saved_role = _load_state(state_path)

    steps: list[dict] = []
    state_dirty = False
    if saved_role and saved_role != cur_role:
        fired = set()
        last_critical_k = 0
        state_dirty = True

    if cp_id and cp_id != saved_cp_id:
        had_prior_state = bool(saved_cp_id or saved_role or fired or last_critical_k)
        is_fresh_compaction = had_prior_state or post_cp_turns <= 1
        saved_cp_id = cp_id
        state_dirty = True
        if is_fresh_compaction:
            fired = set()
            last_critical_k = 0
            rec_sys = (
                "[kratos-recovery] Compaction CHECKPOINT detected in child session. Before next "
                "edit/command, re-read your active spec.md/plan.md anchors ([checkpoint]/[red_lock]) "
                "and (if write-capable) run `git status -sb` to verify branch and workspace state."
                if is_child
                else "[kratos-recovery] Compaction CHECKPOINT detected. Before next edit/dispatch, "
                "re-read kratos/tracks.md, active spec.md/plan.md ([checkpoint]/[red_lock]), run "
                "`git status -sb`, and if running multi-track /goal also check "
                "`.work/morning-digest.md` and `git branch --list \"kratos/track/*\"`."
            )
            rec_md = (
                "🔄 **Kratos Recovery**: Context compaction detected; reminding agent to re-sync "
                "active Track anchors & git branch state."
            )
            steps.append(_make_system_step(rec_sys, rec_md))

    if tokens < clear_below:
        if fired or last_critical_k > 0:
            fired = set()
            last_critical_k = 0
            state_dirty = True
    else:
        approx_k = tokens // 1000
        if last_critical_k > 0 and tokens < (crit_start_k - crit_hyst_k) * 1000:
            last_critical_k = 0
            state_dirty = True
        elif last_critical_k > crit_start_k and tokens >= crit_start_k * 1000:
            cur_bucket_k = crit_start_k + ((approx_k - crit_start_k) // crit_step_k) * crit_step_k
            if cur_bucket_k < last_critical_k and approx_k <= last_critical_k - crit_hyst_k:
                last_critical_k = cur_bucket_k
                state_dirty = True

        if tokens >= crit_start_k * 1000:
            crit_bucket_k = crit_start_k + ((approx_k - crit_start_k) // crit_step_k) * crit_step_k
            if crit_bucket_k > last_critical_k:
                fired, last_critical_k, state_dirty = fired | set(thresholds_k), crit_bucket_k, True
                steps.append(_make_system_step(*_odometer_messages(is_child, "critical", approx_k, thresholds_k, crit_start_k)))
        else:
            crossed = [k for k in thresholds_k if tokens >= k * 1000]
            if crossed and max(crossed) not in fired:
                fired, state_dirty = fired | set(crossed), True
                lvl = "strong" if max(crossed) >= thresholds_k[1] else "soft"
                steps.append(_make_system_step(*_odometer_messages(is_child, lvl, approx_k, thresholds_k, crit_start_k)))

    if steps:
        # Fail silent if state cannot be persisted, preventing per-call reminder/recovery spam.
        if not _save_state(state_path, fired, last_critical_k, saved_cp_id, cur_role):
            return {}
        return {"injectSteps": steps}
    if state_dirty:
        _save_state(state_path, fired, last_critical_k, saved_cp_id, cur_role)
    return {}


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
