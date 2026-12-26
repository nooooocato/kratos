#!/usr/bin/env python3
"""Shared mechanical parser and diff auditor for kratos/PROTOCOL.md §5 gates.

Pure Python stdlib (zero external deps). Reads only Kratos's own ledger contract
(`kratos/PROTOCOL.md` Section 5: L0-L4 and optional L1.5) without hardcoding any
target-project language or framework wordlists.
"""

from __future__ import annotations

import os
from pathlib import Path
import re

PROTOCOL_REL = "kratos/PROTOCOL.md"
CORE_LEVELS = ("L0", "L1", "L2", "L3", "L4")
OPTIONAL_LEVELS = ("L1.5", "L3-PERF")
ALL_LEVELS = ("L0", "L1", "L1.5", "L2", "L3", "L3-PERF", "L4")

FENCE_OPEN_RE = re.compile(r"^(`{3,}|~{3,})")
SEC5_HEADING_RE = re.compile(r"^##\s+5(?:\.(?![A-Za-z0-9])|、|\s|$)")
ANY_H12_RE = re.compile(r"^#{1,2}\s+")
GATE_LINE_RE = re.compile(
    r"^[-*]\s+(?:\*{1,2}|`)?(L(?:1\.5|3-perf|0|1|2|3|4))(?:\*{1,2}|`)?(?=\s|[:：]|$)(.*)$",
    re.IGNORECASE,
)
TRAILING_ITALIC_NOTE_RE = re.compile(r"(?:\s+\*[\(（][^\)）]*[\)）]\*)+\s*$")
PLACEHOLDER_WITH_NOTE_RE = re.compile(
    r"^((?:`+|\*{1,2})?(?:<[^<>]+>|\[(?:TBD|TODO|待)[^\]]*\]|TBD|TODO)(?:`+|\*{1,2})?)"
    r"(?:\s*[\(（][^\)）]*[\)）])+\s*$",
    re.IGNORECASE,
)
PLACEHOLDER_ANGLE_RE = re.compile(r"^<[^<>]+>$")
UNFILLED_LITERAL_RE = re.compile(r"^(?:none|\(none\)|-|—|–)$", re.IGNORECASE)
TBD_RE = re.compile(
    r"^(?:\[?(?:TBD|TODO)(?:[:：\s][^\]]*)?\]?|\[?待[^\]]*\]?)$",
    re.IGNORECASE,
)
NA_EN_RE = re.compile(r"^(?:`+|\*{1,2})?N/A(?:`+|\*{1,2})?(?:\s*[\(（](.*?)[\)）])?\s*$", re.IGNORECASE)
NA_ZH_RE = re.compile(r"^(?:`+|\*{1,2})?(?:暂)?不适用(?:`+|\*{1,2})?(?:\s*[\(（](.*?)[\)）])?\s*$")
NA_PREFIX_RE = re.compile(r"^(?:`+|\*{1,2})?(?:N/A(?:\b|`|\*|$)|(?:暂)?不适用)", re.IGNORECASE)
PLACEHOLDER_REASONS = {
    "",
    "reason",
    "<reason>",
    "原因",
    "<原因>",
    "...",
    "tbd",
    "todo",
    "n/a",
    "none",
    "-",
}


def strip_html_comments_line(line: str, in_comment: bool) -> tuple[str, bool]:
    """Strip HTML comments outside inline backtick spans; return (visible_text, new_in_comment)."""
    out: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        if in_comment:
            end = line.find("-->", i)
            if end == -1:
                return "".join(out), True
            i = end + 3
            in_comment = False
            continue
        if line[i] == "`":
            j = i
            while j < n and line[j] == "`":
                j += 1
            ticks = line[i:j]
            close = line.find(ticks, j)
            if close != -1:
                out.append(line[i : close + len(ticks)])
                i = close + len(ticks)
                continue
            out.append(ticks)
            i = j
            continue
        if line.startswith("<!--", i):
            in_comment = True
            i += 4
            continue
        out.append(line[i])
        i += 1
    return "".join(out), in_comment


def skip_yaml_frontmatter(lines: list[str]) -> int:
    """Skip leading YAML frontmatter when line 0 is `---` and body contains only YAML lines + kv pairs."""
    if not lines or lines[0].strip() != "---":
        return 0
    has_kv = False
    for idx in range(1, len(lines)):
        raw = lines[idx]
        s = raw.strip()
        if s in ("---", "..."):
            return idx + 1 if has_kv else 0
        if not s:
            continue
        if s.startswith(("|", "<!--")):
            return 0
        if s.startswith("#"):
            # Markdown H2+ headings inside `---` blocks indicate horizontal rules, not YAML comments.
            if s.startswith("##"):
                return 0
            continue
        if raw[0] in (" ", "\t") or s.startswith("- "):
            continue
        if re.match(r"^[A-Za-z0-9_.\-]+\s*:", s):
            has_kv = True
            continue
        return 0
    return 0


def read_protocol_worktree(repo: Path) -> str | None:
    """Read kratos/PROTOCOL.md from worktree using exact case-sensitive path matching."""
    cur = repo
    for part in PROTOCOL_REL.split("/"):
        try:
            entries = os.listdir(cur)
        except OSError:
            return None
        if part not in entries:
            return None
        cur = cur / part
    if not cur.is_file():
        return None
    try:
        raw = cur.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:8192]:
        return None
    return raw.decode("utf-8", errors="replace")


def _unwrap_md(text: str) -> str:
    """Unwrap balanced outer markdown code spans or emphasis markers (e.g. `x`, ``x``, **x**)."""
    s = text.strip()
    while s:
        if s.startswith("`"):
            i = 0
            while i < len(s) and s[i] == "`":
                i += 1
            ticks = s[:i]
            if len(s) > 2 * i and s.endswith(ticks) and ticks not in s[i:-i]:
                s = s[i:-i].strip()
                continue
        if len(s) >= 4 and s.startswith("**") and s.endswith("**") and "**" not in s[2:-2]:
            s = s[2:-2].strip()
            continue
        if len(s) >= 2 and s.startswith("*") and s.endswith("*") and "*" not in s[1:-1]:
            s = s[1:-1].strip()
            continue
        break
    return s


def _split_gate_value(rest: str) -> str | None:
    """Extract the gate value after the leftmost label separator without splitting URLs or Windows drives."""
    m = re.search(r"：|:(?:\s+|$)", rest)
    if m:
        return rest[m.end() :]
    m2 = re.search(r":(?!//|:|\\)", rest)
    if m2:
        return rest[m2.end() :]
    return None


def classify_gate_value(raw_value: str) -> dict:
    """Classify a single §5 gate value into CONFIGURED / TBD / NA / BARE_NA / UNFILLED."""
    cleaned = TRAILING_ITALIC_NOTE_RE.sub("", raw_value).strip()
    pm = PLACEHOLDER_WITH_NOTE_RE.match(cleaned)
    if pm:
        cleaned = pm.group(1).strip()
    val = _unwrap_md(cleaned)
    if not val or PLACEHOLDER_ANGLE_RE.match(val) or UNFILLED_LITERAL_RE.match(val):
        return {"kind": "UNFILLED", "value": val, "reason": None}
    if TBD_RE.match(val):
        return {"kind": "TBD", "value": val, "reason": None}

    for rx in (NA_EN_RE, NA_ZH_RE):
        m = rx.match(val)
        if m:
            reason = _unwrap_md(m.group(1) or "")
            if (
                not reason
                or reason.lower() in PLACEHOLDER_REASONS
                or PLACEHOLDER_ANGLE_RE.match(reason)
            ):
                return {"kind": "BARE_NA", "value": val, "reason": None}
            return {"kind": "NA", "value": f"N/A ({reason})", "reason": reason}

    if NA_PREFIX_RE.match(val):
        return {"kind": "BARE_NA", "value": val, "reason": None}

    return {"kind": "CONFIGURED", "value": val, "reason": None}


def parse_protocol_gates(raw_text: str) -> dict:
    """Parse Section 5 (`## 5.`) gate rows from kratos/PROTOCOL.md text."""
    lines = raw_text.lstrip("\ufeff").splitlines()
    start_idx = skip_yaml_frontmatter(lines)

    in_fence_char = ""
    in_fence_len = 0
    in_html_comment = False
    section_found = False
    in_sec5 = False
    raw_entries: dict[str, list[dict]] = {}

    for ln in lines[start_idx:]:
        s = ln.strip()
        if in_fence_char:
            if re.match(rf"^{re.escape(in_fence_char)}{{{in_fence_len},}}\s*$", s):
                in_fence_char = ""
                in_fence_len = 0
            continue
        if not in_html_comment:
            fm = FENCE_OPEN_RE.match(s)
            if fm and not (fm.group(1)[0] == "`" and "`" in s[len(fm.group(1)):]):
                in_fence_char = fm.group(1)[0]
                in_fence_len = len(fm.group(1))
                continue

        visible, in_html_comment = strip_html_comments_line(ln, in_html_comment)
        vs = visible.strip()
        if not vs:
            continue

        if ANY_H12_RE.match(vs):
            if SEC5_HEADING_RE.match(vs):
                section_found = True
                in_sec5 = True
            elif in_sec5:
                in_sec5 = False
            continue

        if not in_sec5:
            continue

        gm = GATE_LINE_RE.match(visible)
        if not gm:
            continue
        level = gm.group(1).upper()
        val_raw = _split_gate_value(gm.group(2))
        if val_raw is None:
            continue
        raw_entries.setdefault(level, []).append(classify_gate_value(val_raw))

    levels: dict[str, dict] = {}
    gaps: list[dict] = []
    na_with_reason: list[dict] = []

    if not section_found:
        gaps.append({"level": "§5", "kind": "MISSING_SECTION"})
    else:
        for lv in ALL_LEVELS:
            entries = raw_entries.get(lv, [])
            if not entries:
                if lv in CORE_LEVELS:
                    levels[lv] = {"kind": "MISSING", "value": "", "reason": None}
                    gaps.append({"level": lv, "kind": "MISSING"})
                continue
            if len(entries) > 1:
                levels[lv] = {
                    "kind": "DUPLICATE",
                    "value": " | ".join(e["value"] or e["kind"] for e in entries),
                    "reason": None,
                }
                gaps.append({"level": lv, "kind": "DUPLICATE"})
                continue
            item = entries[0]
            levels[lv] = item
            if item["kind"] in ("UNFILLED", "BARE_NA"):
                gaps.append({"level": lv, "kind": item["kind"]})
            elif item["kind"] == "TBD" and lv in CORE_LEVELS:
                gaps.append({"level": lv, "kind": "TBD"})
            elif item["kind"] == "NA":
                na_with_reason.append({"level": lv, "reason": item["reason"]})

    return {
        "file": PROTOCOL_REL,
        "section_found": section_found,
        "levels": levels,
        "gaps": gaps,
        "na_with_reason": na_with_reason,
    }


def diff_protocol_gates(base_info: dict | None, head_info: dict | None) -> list[dict]:
    """Return mechanical red flags for unauthorized §5 changes, downgrades, or malformed §5 state.

    Allows legitimate autonomous upgrades (MISSING/UNFILLED/TBD/BARE_NA/NA -> CONFIGURED)
    and clean initial bootstrap (None -> CONFIGURED/TBD/NA).
    """
    flags: list[dict] = []
    if base_info is None and head_info is None:
        return flags

    if base_info is not None and head_info is None:
        flags.append(
            {
                "type": "PROTOCOL_GATE_CHANGED",
                "file": PROTOCOL_REL,
                "line": None,
                "detail": f"`{PROTOCOL_REL}` was deleted; verify explicit human approval",
            }
        )
        return flags

    assert head_info is not None
    if base_info is None:
        if not head_info["section_found"]:
            flags.append(
                {
                    "type": "PROTOCOL_GATE_INVALID",
                    "file": PROTOCOL_REL,
                    "line": None,
                    "detail": f"`{PROTOCOL_REL}` added without a `## 5.` gate section",
                }
            )
            return flags
        for g in head_info["gaps"]:
            if g["kind"] in ("UNFILLED", "BARE_NA", "DUPLICATE", "MISSING"):
                flags.append(
                    {
                        "type": "PROTOCOL_GATE_INVALID",
                        "file": PROTOCOL_REL,
                        "line": None,
                        "detail": (
                            f"`{PROTOCOL_REL}` §5 `{g['level']}` is `{g['kind']}` "
                            "(use a real command, `[TBD: bootstrap]`, or `N/A (<reason>)`)"
                        ),
                    }
                )
        return flags

    if not head_info["section_found"]:
        ftype = "PROTOCOL_GATE_CHANGED" if base_info["section_found"] else "PROTOCOL_GATE_INVALID"
        flags.append(
            {
                "type": ftype,
                "file": PROTOCOL_REL,
                "line": None,
                "detail": f"`{PROTOCOL_REL}` is missing `## 5.` gate section; verify explicit human approval",
            }
        )
        return flags

    for lv in ALL_LEVELS:
        b = base_info["levels"].get(lv)
        h = head_info["levels"].get(lv)
        b_kind = b["kind"] if b else "ABSENT"
        h_kind = h["kind"] if h else "ABSENT"
        b_val = b["value"] if b else ""
        h_val = h["value"] if h else ""

        # Always reject malformed or missing core §5 state in HEAD (cannot whitewash inherited gaps)
        if h_kind in ("UNFILLED", "BARE_NA", "DUPLICATE") or (
            h_kind == "MISSING" and b_kind != "CONFIGURED"
        ):
            origin = "unchanged" if b == h else f"was `{b_kind}`{f' `{b_val}`' if b_val else ''}"
            flags.append(
                {
                    "type": "PROTOCOL_GATE_INVALID",
                    "file": PROTOCOL_REL,
                    "line": None,
                    "detail": (
                        f"`{PROTOCOL_REL}` §5 `{lv}` is `{h_kind}` ({origin}); "
                        "use a real command, `[TBD: bootstrap]`, or `N/A (<reason>)`"
                    ),
                }
            )
            continue

        if b == h:
            continue

        # Allow removing unconfigured optional levels (L1.5 / L3-PERF)
        if lv in OPTIONAL_LEVELS and h_kind == "ABSENT" and b_kind != "CONFIGURED":
            continue

        # Allow legitimate upgrade into a real configured command
        if h_kind == "CONFIGURED" and b_kind != "CONFIGURED":
            continue

        # Flag any change/downgrade/deletion of configured gates or unauthorized N/A write-offs
        if b_kind == "CONFIGURED":
            action = "removed" if h_kind in ("MISSING", "ABSENT") else f"changed to `{h_kind}` (`{h_val}`)"
            flags.append(
                {
                    "type": "PROTOCOL_GATE_CHANGED",
                    "file": PROTOCOL_REL,
                    "line": None,
                    "detail": (
                        f"`{PROTOCOL_REL}` §5 `{lv}` configured command `{b_val}` {action}; "
                        "verify explicit human approval"
                    ),
                }
            )
        elif h_kind in ("NA", "MISSING", "ABSENT", "TBD"):
            if lv in OPTIONAL_LEVELS and b_kind == "ABSENT" and h_kind in ("TBD", "NA"):
                continue
            flags.append(
                {
                    "type": "PROTOCOL_GATE_CHANGED",
                    "file": PROTOCOL_REL,
                    "line": None,
                    "detail": (
                        f"`{PROTOCOL_REL}` §5 `{lv}` changed `{b_kind}` -> `{h_kind}`"
                        f"{f' (`{h_val}`)' if h_val else ''}; verify explicit human approval"
                    ),
                }
            )

    return flags


def detect_protocol_gate_upgrades(base_info: dict | None, head_info: dict | None) -> list[dict]:
    """Return non-blocking audit entries whenever a §5 gate transitions into CONFIGURED."""
    upgrades: list[dict] = []
    if head_info is None or not head_info["section_found"]:
        return upgrades
    for lv in ALL_LEVELS:
        h = head_info["levels"].get(lv)
        if not h or h["kind"] != "CONFIGURED":
            continue
        b = base_info["levels"].get(lv) if (base_info and base_info["section_found"]) else None
        b_kind = b["kind"] if b else "ABSENT"
        if b_kind != "CONFIGURED":
            upgrades.append(
                {
                    "type": "PROTOCOL_GATE_UPGRADED",
                    "level": lv,
                    "from_kind": b_kind,
                    "value": h["value"],
                    "file": PROTOCOL_REL,
                    "line": None,
                    "detail": (
                        f"`{PROTOCOL_REL}` §5 `{lv}` upgraded `{b_kind}` -> `CONFIGURED` "
                        f"(`{h['value']}`); verify real non-stub run (and negative self-test for new guards)"
                    ),
                }
            )
    return upgrades


def format_protocol_gates_line(info: dict) -> str:
    """Render a compact single-line summary for drift_radar / verify_scope text output."""
    parts: list[str] = []
    if info["gaps"]:
        gap_str = ", ".join(f"{g['level']}={g['kind']}" for g in info["gaps"])
        parts.append(f"**[GAPS: {gap_str}]**")
    else:
        parts.append("L0-L4 covered (OK)")
    if info["na_with_reason"]:
        na_str = "; ".join(f"{n['level']} ({n['reason']})" for n in info["na_with_reason"])
        parts.append(f"N/A: {na_str} — check if still valid")
    return f"- Protocol gates (`{info['file']}` §5): {' | '.join(parts)}"
