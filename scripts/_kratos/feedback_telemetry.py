"""Zero-leak numeric-only telemetry summary projector for Kratos feedback.

Security & privacy invariants (stdlib-only, `python -B -S` safe):
- Strict 36-char UUID validation before invoking `agy-telemetry inspect <uuid> --json`.
- NEVER passes `--with-control` (prevents cross-repo control-session leakage).
- Always isolates subprocesses with `AGY_TELEMETRY_DISABLED=1`, `shell=False`, 15s timeout.
- Whitelist-projects ONLY numeric aggregates, safe pool enums, and public model identifiers.
  NEVER reads or emits repo names, file paths, hashed file refs, track/spike slugs, CLI args,
  command retries, worker member names, user rating prose, or any UUIDs.
- Fail-open (`None`) whenever `agy-telemetry` is absent, errors, times out, or emits invalid JSON.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess

TELEMETRY_TIMEOUT_SEC = 15
MAX_TELEMETRY_STDOUT_BYTES = 16 * 1024 * 1024

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_ALLOWED_VALIDITY = frozenset({"VALID", "INVALID", "PARTIAL"})
_ALLOWED_POOLS = ("gemini_shared", "claude_pool", "other")
_SAFE_MODEL_RE = re.compile(
    r"^(?:gemini|claude|gpt|o[1-9]|deepseek|qwen)"
    r"(?:[-_](?:[0-9]{1,4}(?:\.[0-9]{1,2})?|[0-9]{1,4}[bk]|4o|r[0-9]{1,3}|v[0-9]{1,3}|"
    r"neon|helium|carbon|hydrogen|pro|flash|lite|ultra|nano|"
    r"opus|sonnet|haiku|mini|turbo|fast|thinking|reasoning|tiered|"
    r"coder|chat|instruct|preview|exp|latest|low|med|medium|high|xhigh)){0,8}$",
    re.IGNORECASE,
)


def validate_telemetry_cid(raw_cid: str) -> str:
    val = (raw_cid or "").strip().lower()
    if not _UUID_RE.fullmatch(val):
        raise ValueError(
            "invalid conversation UUID for --telemetry-summary "
            "(expected 36-char UUID `xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`)."
        )
    return val


def discover_telemetry_bin(plugin_root: Path) -> str | None:
    """Locate local `agy-telemetry` executable, or None if unavailable."""
    if "KRATOS_AGY_TELEMETRY_BIN" in os.environ:
        override = os.environ.get("KRATOS_AGY_TELEMETRY_BIN", "").strip()
        if not override or override.lower() in {"none", "off", "disabled", "0"}:
            return None
        cand = Path(override)
        return str(cand) if cand.is_file() else None

    bin_dir = plugin_root.parent / "agy-telemetry" / "bin"
    candidates = (
        ("agy-telemetry.cmd", "agy-telemetry.exe", "agy-telemetry")
        if os.name == "nt"
        else ("agy-telemetry", "agy-telemetry.sh")
    )
    for name in candidates:
        cand = bin_dir / name
        if cand.is_file():
            return str(cand)
    return shutil.which("agy-telemetry")


def _finite_float(val: float, default: float = 0.0) -> float:
    return val if math.isfinite(val) else default


def _as_float(val: object, default: float = 0.0) -> float:
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, (int, float)):
        try:
            fval = float(val)
        except (OverflowError, ValueError):
            return default
        return fval if math.isfinite(fval) else default
    return default


def _as_int(val: object, default: int = 0) -> int:
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        if not math.isfinite(val):
            return default
        try:
            return int(round(val))
        except (OverflowError, ValueError):
            return default
    return default


def _safe_model_id(raw: object) -> str:
    if not isinstance(raw, str):
        return "other"
    cand = raw.strip()
    if not cand or len(cand) > 64:
        return "other"
    if _SAFE_MODEL_RE.fullmatch(cand):
        return cand
    return "other"


def project_telemetry_summary(raw: object) -> dict[str, object] | None:
    """Whitelist-project `agy-telemetry inspect --json` into numeric-only aggregates."""
    if not isinstance(raw, dict):
        return None

    raw_validity = str(raw.get("validity_status") or "").strip().upper()
    validity = raw_validity if raw_validity in _ALLOWED_VALIDITY else "UNKNOWN"

    task = raw.get("task") if isinstance(raw.get("task"), dict) else {}
    tokens = task.get("tokens") if isinstance(task.get("tokens"), dict) else {}
    cost_split = raw.get("cost_split") if isinstance(raw.get("cost_split"), dict) else {}
    cs_root = cost_split.get("root") if isinstance(cost_split.get("root"), dict) else {}
    cs_children = cost_split.get("children") if isinstance(cost_split.get("children"), dict) else {}
    cs_by_kind = cs_children.get("by_kind") if isinstance(cs_children.get("by_kind"), dict) else {}

    root_cost = max(0.0, _as_float(cs_root.get("est_cost_usd")))
    child_cost = max(0.0, _as_float(cs_children.get("est_cost_usd")))
    sum_cost = _finite_float(root_cost + child_cost, 0.0)
    total_cost = max(0.0, _as_float(tokens.get("est_cost_usd"), sum_cost))
    if total_cost == 0.0 and sum_cost > 0.0:
        total_cost = sum_cost
    root_ratio = (
        min(1.0, max(0.0, _finite_float(root_cost / total_cost, 0.0))) if total_cost > 0.0 else 0.0
    )
    root_cost_pct = round(root_ratio * 100.0, 1)

    active_raw = (
        task.get("tree_wall_active_sec")
        if task.get("tree_wall_active_sec") is not None
        else task.get("approx_active_120s")
        if task.get("approx_active_120s") is not None
        else task.get("active_duration_sec")
    )
    active_sec = max(0, _as_int(active_raw))
    wall_span_sec = max(0, _as_int(task.get("wall_span_sec")))

    swarm_kind = cs_by_kind.get("swarm") if isinstance(cs_by_kind.get("swarm"), dict) else {}
    sub_kind = cs_by_kind.get("subagent") if isinstance(cs_by_kind.get("subagent"), dict) else {}
    swarm_children = max(0, _as_int(swarm_kind.get("count")))
    subagent_children = max(0, _as_int(sub_kind.get("count")))
    children_total = max(0, _as_int(cs_children.get("count")))
    if children_total == 0:
        child_nodes = raw.get("child_nodes")
        if isinstance(child_nodes, list):
            children_total = len(child_nodes)
            if swarm_children == 0 and subagent_children == 0:
                for node in child_nodes:
                    if isinstance(node, dict):
                        k = str(node.get("kind") or "").lower()
                        if k == "swarm":
                            swarm_children += 1
                        elif k == "subagent":
                            subagent_children += 1

    tree_tl = raw.get("tree_timeline") if isinstance(raw.get("tree_timeline"), dict) else {}
    work_conc = tree_tl.get("work_concurrency") if isinstance(tree_tl.get("work_concurrency"), dict) else {}
    concurrency_mean = round(max(0.0, _as_float(work_conc.get("mean"))), 2)
    worker_concurrency_mean = round(max(0.0, _as_float(work_conc.get("worker_mean"))), 2)

    raw_hit = _as_float(tokens.get("cache_hit_rate"), 0.0)
    cache_hit_pct = round(max(0.0, min(1.0, raw_hit)) * 100.0, 1)
    cache_cliffs = len(raw["cache_cliffs"]) if isinstance(raw.get("cache_cliffs"), list) else 0
    repeat_read_files_count = (
        len(raw["repeat_read_files"]) if isinstance(raw.get("repeat_read_files"), list) else 0
    )

    pools_raw = task.get("pools") if isinstance(task.get("pools"), dict) else {}
    pool_costs: dict[str, float] = {}
    for pool_name in _ALLOWED_POOLS:
        entry = pools_raw.get(pool_name)
        if isinstance(entry, dict):
            c = max(0.0, _as_float(entry.get("est_cost_usd")))
            if c > 0.0:
                pool_costs[pool_name] = c
    pool_sum = _finite_float(sum(pool_costs.values()), 0.0)
    pool_cost_pct = (
        {
            k: round(min(1.0, max(0.0, _finite_float(v / pool_sum, 0.0))) * 100.0, 1)
            for k, v in pool_costs.items()
        }
        if pool_sum > 0.0
        else {}
    )

    model_agg: dict[str, dict[str, float | int]] = {}
    raw_models = raw.get("model_breakdown")
    if isinstance(raw_models, list):
        for item in raw_models:
            if not isinstance(item, dict):
                continue
            mid = _safe_model_id(item.get("model"))
            calls = max(0, _as_int(item.get("calls")))
            cost = max(0.0, _as_float(item.get("est_cost_usd")))
            if calls == 0 and cost == 0.0:
                continue
            cur = model_agg.setdefault(mid, {"calls": 0, "est_cost_usd": 0.0})
            cur["calls"] = int(cur["calls"]) + calls
            cur["est_cost_usd"] = _finite_float(float(cur["est_cost_usd"]) + cost, float(cur["est_cost_usd"]))
    model_calls = [
        {
            "model": mid,
            "calls": int(stats["calls"]),
            "est_cost_usd": round(float(stats["est_cost_usd"]), 2),
        }
        for mid, stats in sorted(
            model_agg.items(),
            key=lambda kv: (-float(kv[1]["est_cost_usd"]), -int(kv[1]["calls"]), kv[0]),
        )[:6]
    ]

    pool_part = (
        "/".join(f"{k}:{v:.0f}%" for k, v in pool_cost_pct.items())
        if pool_cost_pct
        else "none"
    )
    model_part = (
        "/".join(f"{m['model']}:{m['calls']}" for m in model_calls)
        if model_calls
        else "none"
    )
    summary_line = (
        f"telemetry({validity}): cost=${total_cost:.2f} (root {root_cost_pct:.0f}%), "
        f"active={active_sec}s/wall={wall_span_sec}s, "
        f"children={children_total} (swarm={swarm_children}, sub={subagent_children}), "
        f"conc={concurrency_mean:.2f} (worker={worker_concurrency_mean:.2f}), "
        f"cache_hit={cache_hit_pct:.1f}% (cliffs={cache_cliffs}, repeat_reads={repeat_read_files_count}), "
        f"pools={pool_part}, models={model_part}"
    )

    return {
        "validity": validity,
        "est_cost_usd": round(total_cost, 2),
        "root_cost_pct": root_cost_pct,
        "active_sec": active_sec,
        "wall_span_sec": wall_span_sec,
        "children_total": children_total,
        "swarm_children": swarm_children,
        "subagent_children": subagent_children,
        "concurrency_mean": concurrency_mean,
        "worker_concurrency_mean": worker_concurrency_mean,
        "cache_hit_pct": cache_hit_pct,
        "cache_cliffs": cache_cliffs,
        "repeat_read_files_count": repeat_read_files_count,
        "pool_cost_pct": pool_cost_pct,
        "model_calls": model_calls,
        "summary_line": summary_line,
    }


def fetch_telemetry_summary(plugin_root: Path, raw_cid: str) -> dict[str, object] | None:
    """Invoke local `agy-telemetry inspect <uuid> --json` and return numeric-only projection."""
    cid = validate_telemetry_cid(raw_cid)
    bin_path = discover_telemetry_bin(plugin_root)
    if not bin_path:
        return None
    env = dict(os.environ)
    env["AGY_TELEMETRY_DISABLED"] = "1"
    try:
        proc = subprocess.run(
            [bin_path, "inspect", cid, "--json"],
            capture_output=True,
            env=env,
            timeout=TELEMETRY_TIMEOUT_SEC,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout or len(proc.stdout) > MAX_TELEMETRY_STDOUT_BYTES:
        return None
    try:
        parsed = json.loads(proc.stdout.decode("utf-8", errors="replace"))
        return project_telemetry_summary(parsed)
    except (ValueError, OverflowError, TypeError):
        return None
