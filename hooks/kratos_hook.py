#!/usr/bin/env python3
"""Cross-OS Antigravity lifecycle hook for Kratos (stdlib-only, python -B -S safe).

Guards (active ONLY in workspaces containing `kratos/PROTOCOL.md`, strict fail-open):
1. PreToolUse (`swarm`): ensures `swarm(action="add")` briefs enforce
   `swarm_wait(mentions_only=true)` and, when `agy-fast` CLI is detected locally,
   appends a 1-line batching CLI hint (hooks do not dispatch inside swarm workers).
2. PreToolUse (`invoke_subagent`): blocks blind `inherit`/`auto`/`default`/unset `Model`
   when caller runs on a flagship tier (explicit flagship model names are allowed).
3. PreInvocation (root coordinator only): backward tail-read of `transcriptPath` with a
   `CHECKPOINT` compaction barrier and per-conversation hysteresis state file (`<150K`
   reset, `250K` soft / `350K` strong reminders) to curb >250K cache-cliff re-billing.
"""

from __future__ import annotations

import hashlib
import json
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

_FLAGSHIP_MODEL_RE = re.compile(
    r"(?:(?<![A-Za-z])neon(?![A-Za-z])[^\n]{0,24}(?<![A-Za-z])xhigh(?![A-Za-z])|"
    r"(?<![A-Za-z])carbon(?![A-Za-z])[^\n]{0,24}(?<![A-Za-z])high(?![A-Za-z])|"
    r"(?<![A-Za-z])(?:opus|sonnet|orchestrator)(?![A-Za-z]))",
    re.IGNORECASE,
)
_EXEMPT_SWARM_NAME_RE = re.compile(r"^(?:monitor|narrator)(?:-\d+)?$", re.IGNORECASE)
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
_SAFE_CLI_PATH_RE = re.compile(r"^[A-Za-z0-9_./:@ +\-]+$")
_EXEMPT_SUBAGENT_TYPES = frozenset({"image-generator"})
_DENIED_SUBAGENT_MODELS = frozenset({"", "inherit", "auto", "default"})
_AUTO_CALLER_MODELS = frozenset({"", "auto", "default"})
_MENTIONS_GUARD_LINE = (
    "[Kratos Guard] Wait via swarm_wait(mentions_only=true) passing received max seq "
    "to since (never own post seq); stay silent unless @mentioned."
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
        f"`{fast_cli}` (e.g. `search --text <q>`, `outline <f1> <f2>`, "
        f"`edit --best-effort --from-file <json>`; `--help` for flags)."
    )


def _models_doc_path() -> str:
    plugin_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(plugin_root, "references", "agy-models.md").replace("\\", "/")


def _as_int(val: object) -> int:
    if isinstance(val, bool):
        return 0
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val)
    if isinstance(val, str):
        try:
            return int(val.strip())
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
        if action != "add":
            return {}
        worker_name = str(args.get("name") or "").strip()
        if worker_name and _EXEMPT_SWARM_NAME_RE.match(worker_name):
            return {}
        brief = args.get("brief")
        tasks = args.get("tasks")
        has_brief = isinstance(brief, str) and bool(brief.strip())
        has_tasks = isinstance(tasks, list) and len(tasks) > 0
        if not has_brief and not has_tasks:
            return {}
        combined_text = (brief if has_brief else "") + "\n" + (
            "\n".join(str(t) for t in tasks) if has_tasks else ""
        )
        additions: list[str] = []
        if not (
            has_brief
            and _MENTIONS_ONLY_TRUE_RE.search(brief)
            and not _MENTIONS_ONLY_FALSE_RE.search(combined_text)
            and not _NEGATED_MENTIONS_TRUE_RE.search(combined_text)
        ):
            additions.append(_MENTIONS_GUARD_LINE)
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
        caller_model = str(payload.get("modelName") or "").strip()
        if caller_model.lower() in _AUTO_CALLER_MODELS:
            tp = payload.get("transcriptPath")
            if isinstance(tp, str) and tp.strip():
                inferred = _tail_latest_model(tp.strip())
                if inferred:
                    caller_model = inferred
        if not _FLAGSHIP_MODEL_RE.search(caller_model):
            return {}
        type_name = str(args.get("TypeName") or "").strip().lower()
        if type_name in _EXEMPT_SUBAGENT_TYPES:
            return {}
        raw_model = args.get("Model")
        model_val = "" if raw_model is None else str(raw_model).strip()
        if model_val.lower() in _DENIED_SUBAGENT_MODELS:
            return {
                "decision": "deny",
                "reason": (
                    f"Kratos Guard: caller runs on flagship model ({caller_model}); "
                    "do not leave invoke_subagent Model unset, 'inherit', 'auto', or 'default'. "
                    f"Pass an explicit Model per {_models_doc_path()} "
                    "(if cold verification genuinely requires the flagship tier, pass "
                    "its explicit model name instead of 'inherit')."
                ),
            }
        return {}

    return {}


def _extract_model_from_row(row: dict) -> str:
    """Extract a concrete (non-auto) model identifier from a PLANNER_RESPONSE row."""
    for key in ("model", "modelName", "model_name"):
        val = row.get(key)
        if isinstance(val, str):
            cleaned = val.strip()
            if cleaned and cleaned.lower() not in _AUTO_CALLER_MODELS:
                return cleaned
    return ""


def _tail_latest_model(transcript_path: str) -> str:
    """Return latest concrete PLANNER_RESPONSE model name from transcript tail (for caller model='auto')."""
    if not transcript_path:
        return ""
    try:
        size = os.path.getsize(transcript_path)
    except OSError:
        return ""
    if size <= 0:
        return ""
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
                lines = buf.splitlines()
                if pos > 0 and lines:
                    carry = lines[0]
                    lines = lines[1:]
                else:
                    carry = b""
                for raw in reversed(lines):
                    if b'"PLANNER_RESPONSE"' not in raw:
                        continue
                    try:
                        row = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(row, dict) or row.get("type") != "PLANNER_RESPONSE":
                        continue
                    found = _extract_model_from_row(row)
                    if found:
                        return found
    except OSError:
        return ""
    return ""


def tail_context_tokens(transcript_path: str) -> int | None:
    """Return latest prompt context tokens (`input + cache_read`), or `0` on CHECKPOINT."""
    if not transcript_path:
        return None
    try:
        size = os.path.getsize(transcript_path)
    except OSError:
        return None
    if size <= 0:
        return None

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
                lines = buf.splitlines()
                if pos > 0 and lines:
                    carry = lines[0]
                    lines = lines[1:]
                else:
                    carry = b""
                for raw in reversed(lines):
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
                        return 0
                    if rtype == "PLANNER_RESPONSE":
                        total = _as_int(row.get("input_tokens")) + _as_int(
                            row.get("cache_read_tokens")
                        )
                        if total > 0:
                            return total
    except OSError:
        return None
    return None


def _state_file_path(payload: dict, cid: str) -> str:
    digest = hashlib.sha256(cid.encode("utf-8", "replace")).hexdigest()[:16]
    art_dir = payload.get("artifactDirectoryPath")
    if isinstance(art_dir, str) and art_dir.strip():
        return os.path.join(art_dir.strip(), "scratch", f".kratos_odometer_{digest}.json")
    return os.path.join(tempfile.gettempdir(), f"kratos-odometer-{digest}.json")


def _load_fired(state_path: str) -> set[int]:
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return set()
    if not isinstance(data, dict):
        return set()
    raw = data.get("fired")
    if not isinstance(raw, list):
        return set()
    return {x for x in raw if isinstance(x, int) and not isinstance(x, bool)}


def _save_fired(state_path: str, fired: set[int]) -> bool:
    tmp_path = f"{state_path}.{os.getpid()}.tmp"
    try:
        parent = os.path.dirname(state_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump({"fired": sorted(fired)}, f, separators=(",", ":"))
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
    tokens = tail_context_tokens(tp.strip())
    if tokens is None:
        return {}

    cid = str(payload.get("conversationId") or "unknown").strip() or "unknown"
    state_path = _state_file_path(payload, cid)
    fired = _load_fired(state_path)

    if tokens < _CLEAR_BELOW_TOKENS:
        if fired:
            _save_fired(state_path, set())
        return {}

    crossed = [k for k in _THRESHOLDS_K if tokens >= k * 1000]
    if not crossed:
        return {}
    top_k = max(crossed)
    if top_k in fired:
        return {}

    new_fired = fired | set(crossed)
    # Fail silent if state cannot be persisted, preventing per-call reminder spam.
    if not _save_fired(state_path, new_fired):
        return {}

    approx_k = tokens // 1000
    if top_k >= 350:
        user_md = (
            f"⚠️ **Kratos Odometer**: Context reached **~{approx_k}K** tokens "
            "(nearing 500K auto-compaction). Finish the current milestone/Track and "
            "switch to a fresh window or `/compact` (do not start another Track here)."
        )
        sys_msg = (
            f"[kratos-odometer] Context ~{approx_k}K tokens (>=350K, nearing 500K "
            "auto-compaction). Do not expand scope or start another Track in this "
            "window (even under /goal); finish the current milestone/Track cleanly "
            "and hand off to a fresh window or /compact."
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
