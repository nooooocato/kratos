#!/usr/bin/env python3
"""Cross-OS Antigravity lifecycle hook for Kratos (stdlib-only, python -B -S safe).

Guards (active ONLY in workspaces containing `kratos/PROTOCOL.md`, strict fail-open):
1. PreToolUse (`swarm`): enforces explicit `model` + blocked-tier blacklist on
   `swarm(action="add"|"model")` (`fork` exempts missing `model` only to preserve KV cache;
   `narrator` exempt), injects `swarm_wait(mentions_only=true)`, star-topology reminder,
   `2-Fix` stop-loss guard, and local `agy-fast` CLI hint (plugin hooks do not dispatch
   inside swarm workers), and tracks active non-narrator workers for compaction recovery.
2. PreToolUse (`invoke_subagent`): enforces explicit `Model` + blocked-tier blacklist
   (`image-generator` exempt; `browser` allows host default `flash`; rejects unset/aliases).
3. PreInvocation (Root & `invoke_subagent` Child, in `hooks/_odometer.py`): 16MB chunk-filtered
   `CHECKPOINT` compaction cold-reload (`[kratos-recovery]` with zero-subprocess `.work/`
   hazard probes & sticky Root role latch) and per-session odometer (Root: gentle UI-only
   cost advisories at `250K`/`380K`, zero halt triggers; Child: `<110K` reset, `180K` soft /
   `240K` hard yield + `kratos_ctl salvage` / `>=280K` `+30K`).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import _odometer as _odometer_mod


def _load_odometer_module():
    hook_dir = os.path.dirname(os.path.abspath(__file__))
    odo_path = os.path.join(hook_dir, "_odometer.py")
    spec = importlib.util.spec_from_file_location("_kratos_odometer_private", odo_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {odo_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_odometer: _odometer_mod = _load_odometer_module()

# Re-export odometer entrypoints for callers importing `hooks/kratos_hook.py` directly.
is_child_session = _odometer.is_child_session
tail_context_tokens = _odometer.tail_context_tokens


def handle_pre_invocation(payload: dict, *, ws_root: str | None = None) -> dict:
    resolved_root = ws_root if ws_root is not None else find_kratos_root(payload)
    return _odometer.handle_pre_invocation(payload, ws_root=resolved_root)

_MAX_STDIN_BYTES = 4 * 1024 * 1024
_MAX_WALK_UP = 32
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


def _find_dir_kratos_root(start_path: str) -> str | None:
    if not start_path or not os.path.isabs(start_path):
        return None
    try:
        cur = os.path.abspath(start_path)
    except (OSError, ValueError):
        return None
    if os.path.isfile(cur):
        cur = os.path.dirname(cur)
    for _ in range(_MAX_WALK_UP):
        if os.path.isfile(os.path.join(cur, "kratos", "PROTOCOL.md")):
            return cur
        if os.path.exists(os.path.join(cur, ".git")):
            return None
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            return None
        cur = parent
    return None


def find_kratos_root(payload: dict) -> str | None:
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
        found = _find_dir_kratos_root(path)
        if found is not None:
            return found
    return None


def is_kratos_workspace(payload: dict) -> bool:
    return find_kratos_root(payload) is not None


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
        if action == "kill":
            _odometer.update_swarm_workers(payload, "kill", args)
            return {}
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
        _odometer.update_swarm_workers(payload, "add", args)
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
        new_brief = brief.rstrip() + "\n\n" + extra_block if has_brief else extra_block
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


def dispatch(payload: dict) -> dict:
    if not isinstance(payload, dict):
        return {}
    ws_root = find_kratos_root(payload)
    if ws_root is None:
        return {}
    event = str(payload.get("hookEventName") or "").strip()
    if event == "PreToolUse":
        return handle_pre_tool_use(payload)
    if event == "PreInvocation":
        return _odometer.handle_pre_invocation(payload, ws_root=ws_root)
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
