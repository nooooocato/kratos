#!/usr/bin/env python3
"""Zero-mirror static wiring & protocol-tag analyzer for the Kratos plugin.

Design invariants:
- Pure `analyze_plugin(repo_root)` works on both the real plugin and temp-dir fixtures.
- Zero hand-maintained file-path mirror tables: tag locations and wiring graphs are
  computed dynamically from actual docs and Python script ASTs.
- Reachability BFS from entry roots (`rules/`, `skills/`) blocks mutual orphan rings
  and orphan contagion across references, assets, and scripts.
- Package-aware AST import resolution traces `scripts/_*` subpackages strictly through
  valid imports (rejecting runtime-illegal relative imports and prose-mention bypasses).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re

from wiring_parsers import (  # noqa: F401 - re-exported for callers/tests
    ASSET_DEPLOY_ALIASES,
    NON_TAG_TOKENS,
    build_module_index,
    doc_references_asset,
    doc_references_plugin_file,
    extract_html_comments,
    extract_mermaid_blocks,
    extract_model_codenames,
    extract_outer_brackets,
    extract_skill_mentions,
    extract_tags,
    find_skill_cycles,
    normalize_tag,
    normalized_char_count,
    parse_script_ast,
    parse_script_ast_detailed,
    preprocess_doc,
    resolve_local_imports,
    strip_fenced_code,
    strip_frontmatter,
    strip_html_comments,
    strip_inline_code,
    strip_markdown_links,
)

DOC_DIRS: tuple[str, ...] = ("rules", "skills", "references", "assets")

# Thin canonical tag vocabulary (ZERO hardcoded file lists!).
# Cross-file tags MUST appear in >= 2 distinct reachable files (catching dangling single-side wiring).
CROSS_FILE_TAGS: frozenset[str] = frozenset(
    {
        "[red_lock]",
        "[checkpoint]",
        "[TEST_DISPUTE]",
        "[CONTRACT_MUTATION]",
        "[DEGRADED: same-session red tests]",
        "[DEGRADED: same-session review]",
        "[DEGRADED]",
        "[Live]",
        "[Horizon]",
        "[Verified]",
        "[Stale?]",
        "[TBD: bootstrap]",
        "[真 Bug]",
        "[未定义 UB]",
        "[体验摩擦]",
    }
)

# Local tags are scoped to a single doc/protocol card (must still appear in >= 1 file).
LOCAL_TAGS: frozenset[str] = frozenset(
    {
        "[DEGRADED: same-session council]",
        "[External]",
        "[R1_DONE]",
        "[KILL_SWITCH_HIT]",
        "[GRADUATED_TO_CI]",
        "[BOUNCE_BACK]",
    }
)

# Intentional bidirectional skill-to-skill workflow loops (checked strictly: no stale entries).
ALLOWED_SKILL_CYCLES: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"kratos-work", "kratos-review"}),
        frozenset({"kratos-track", "kratos-spike"}),
    }
)

# Normalized (whitespace-collapsed, newline-free) char budget across reachable DOC_DIRS docs
# (includes frontmatter & fenced code blocks so neither can hide token bloat).
DOC_CHAR_WATERMARK = 54_000
MAX_REACHABLE_DOC_CHARS = 56_000
MAX_PROVISIONAL_CLAUSES = 3

_PROVISIONAL_COMMENT_RE = re.compile(r"<!--\s*provisional(?![A-Za-z0-9])", re.IGNORECASE)
_VISIBLE_PROVISIONAL_HEADING_RE = re.compile(
    r"^#+\s+.*[(\uff08\[][^)\uff09\]]*(?<![A-Za-z0-9])provisional(?![A-Za-z0-9])[^)\uff09\]]*[)\uff09\]]",
    re.IGNORECASE | re.MULTILINE,
)

_HOOK_SCRIPT_REF_RE = re.compile(
    r"""(?:^|[\s"'=;|&(])(?:\.[\\/]|(?:\$\{?PLUGIN_ROOT\}?|%PLUGIN_ROOT%)[\\/])?hooks[\\/]([A-Za-z0-9_./\\\-]+)"""
)
_PY3_FIRST_SEGMENT_RE = re.compile(r"""^(?:[("' ]*(?:/usr/bin/env\s+)?)python3\b""")
_FLAT_HOOK_EVENTS = ("SessionStart", "PreInvocation", "PostInvocation", "Stop")
_GROUPED_HOOK_EVENTS = ("PreToolUse", "PostToolUse")
_ALLOWED_HOOK_SPEC_KEYS = frozenset({"enabled", *_FLAT_HOOK_EVENTS, *_GROUPED_HOOK_EVENTS})


@dataclass(frozen=True)
class AuditFinding:
    code: str
    path: str
    detail: str


@dataclass
class AuditReport:
    skills: list[str] = field(default_factory=list)
    skill_edges: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    cycles: list[frozenset[str]] = field(default_factory=list)
    tag_locations: dict[str, list[str]] = field(default_factory=dict)
    cross_file_tags: frozenset[str] = field(default_factory=lambda: CROSS_FILE_TAGS)
    model_codenames: list[str] = field(default_factory=list)
    reachable_doc_chars: int = 0
    max_reachable_chars: int = MAX_REACHABLE_DOC_CHARS
    provisional_clauses: list[str] = field(default_factory=list)
    max_provisional_clauses: int = MAX_PROVISIONAL_CLAUSES
    findings: list[AuditFinding] = field(default_factory=list)


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _is_top_level_public_script(rel_posix: str) -> bool:
    """Only top-level non-underscore `scripts/<tool>.py` CLI files may seed reachability from docs."""
    parts = Path(rel_posix).parts
    return len(parts) == 2 and parts[0] == "scripts" and not parts[1].startswith("_")


def _check_routing_and_paths(
    repo_root: Path,
    cleaned_docs: dict[str, str],
    skill_set: set[str],
    report: AuditReport,
) -> None:
    adapter_rel = "rules/kratos_adapter.md"
    if adapter_rel not in cleaned_docs:
        report.findings.append(
            AuditFinding("MISSING_ADAPTER", adapter_rel, "master adapter rule file is missing")
        )
    else:
        routed = extract_skill_mentions(cleaned_docs[adapter_rel])
        for missing in sorted(skill_set - routed):
            report.findings.append(
                AuditFinding("MISSING_ADAPTER_ROUTE", adapter_rel, f"skill `{missing}` not routed")
            )

    for rel, txt in cleaned_docs.items():
        for mentioned in sorted(extract_skill_mentions(txt)):
            if mentioned not in skill_set:
                report.findings.append(
                    AuditFinding("UNKNOWN_SKILL_REF", rel, f"references unknown skill `{mentioned}`")
                )

    for rel, txt in cleaned_docs.items():
        for subpath in re.findall(r"<plugin_dir>/([A-Za-z0-9_./\-]+)", txt):
            is_dir_ref = subpath.endswith("/")
            cleaned = subpath.rstrip("/.,;)")
            if not cleaned:
                report.findings.append(
                    AuditFinding("BROKEN_PLUGIN_PATH", rel, f"empty/degenerate `<plugin_dir>/{subpath}`")
                )
                continue
            target = (repo_root / cleaned).resolve()
            in_bounds = target.is_relative_to(repo_root) and target != repo_root
            kind_ok = target.is_dir() if is_dir_ref else target.is_file()
            if not (in_bounds and kind_ok):
                report.findings.append(
                    AuditFinding("BROKEN_PLUGIN_PATH", rel, f"invalid or missing `<plugin_dir>/{subpath}`")
                )


def _check_skills_and_cycles(
    skills: list[str],
    skill_set: set[str],
    cleaned_docs: dict[str, str],
    ref_files: list[str],
    script_files: list[str],
    allowed_cycles: frozenset[frozenset[str]],
    report: AuditReport,
) -> None:
    public_scripts = [s for s in script_files if _is_top_level_public_script(s)]
    for skill in skills:
        rel = f"skills/{skill}/SKILL.md"
        body = cleaned_docs[rel]
        next_skills = sorted(s for s in extract_skill_mentions(body) if s != skill and s in skill_set)
        used_refs = sorted(r for r in ref_files if doc_references_plugin_file(body, r))
        used_scripts = sorted(s for s in public_scripts if doc_references_plugin_file(body, s))
        report.skill_edges[skill] = {
            "skills": next_skills,
            "refs": used_refs,
            "scripts": used_scripts,
        }

    adj = {s: info["skills"] for s, info in report.skill_edges.items()}
    cycles = find_skill_cycles(adj)
    report.cycles = cycles
    cycle_set = set(cycles)
    for unexpected in sorted(cycle_set - allowed_cycles, key=lambda c: sorted(c)):
        report.findings.append(
            AuditFinding("UNEXPECTED_CYCLE", "skills/", f"unexpected skill cycle {sorted(unexpected)}")
        )
    for stale in sorted(allowed_cycles - cycle_set, key=lambda c: sorted(c)):
        report.findings.append(
            AuditFinding("STALE_ALLOWED_CYCLE", "skills/", f"stale allowed cycle {sorted(stale)}")
        )


def _walk_python_imports(
    repo_root: Path,
    base_dir: str,
    py_files: list[str],
    direct_seeds: set[str],
    report: AuditReport,
) -> tuple[set[str], dict[str, list[str]]]:
    """BFS local Python imports starting from `direct_seeds` using package-aware AST resolution."""
    mod_to_file = build_module_index(py_files, base_dir)
    reachable = set(direct_seeds)
    queue = [s for s in sorted(direct_seeds) if s.endswith(".py")]
    literals_by_script: dict[str, list[str]] = {}
    while queue:
        cur = queue.pop()
        import_entries, literals = parse_script_ast_detailed(repo_root / cur)
        literals_by_script[cur] = literals
        targets, rel_errors = resolve_local_imports(cur, base_dir, mod_to_file, import_entries)
        for err in rel_errors:
            report.findings.append(AuditFinding("INVALID_RELATIVE_IMPORT", cur, err))
        for target in sorted(targets):
            if target not in reachable:
                reachable.add(target)
                queue.append(target)
    return reachable, literals_by_script


def _check_reachability(
    repo_root: Path,
    cleaned_docs: dict[str, str],
    asset_files: list[str],
    ref_files: list[str],
    script_files: list[str],
    report: AuditReport,
) -> tuple[list[str], set[str], dict[str, list[str]]]:
    entry_docs = [rel for rel in cleaned_docs if rel.startswith(("rules/", "skills/"))]

    reachable_assets: set[str] = set()
    for entry in entry_docs:
        txt = cleaned_docs[entry]
        for asset in asset_files:
            if doc_references_asset(txt, asset):
                reachable_assets.add(asset)
    asset_queue = list(reachable_assets)
    while asset_queue:
        cur = asset_queue.pop()
        txt = cleaned_docs[cur]
        for asset in asset_files:
            if asset != cur and asset not in reachable_assets and doc_references_asset(txt, asset):
                reachable_assets.add(asset)
                asset_queue.append(asset)
    for orphan_asset in sorted(set(asset_files) - reachable_assets):
        report.findings.append(
            AuditFinding("ORPHAN_ASSET", orphan_asset, "not reachable from rules/ or skills/")
        )

    ref_seeds = entry_docs + sorted(reachable_assets)
    reachable_refs: set[str] = set()
    for seed in ref_seeds:
        txt = cleaned_docs[seed]
        for ref in ref_files:
            if doc_references_plugin_file(txt, ref):
                reachable_refs.add(ref)
    ref_queue = list(reachable_refs)
    while ref_queue:
        cur = ref_queue.pop()
        txt = cleaned_docs[cur]
        for ref in ref_files:
            if ref != cur and ref not in reachable_refs and doc_references_plugin_file(txt, ref):
                reachable_refs.add(ref)
                ref_queue.append(ref)
    for orphan_ref in sorted(set(ref_files) - reachable_refs):
        report.findings.append(
            AuditFinding("ORPHAN_REF", orphan_ref, "not reachable from rules/, skills/, or live assets")
        )

    live_docs = entry_docs + sorted(reachable_assets) + sorted(reachable_refs)
    direct_scripts = {
        s
        for s in script_files
        if _is_top_level_public_script(s)
        and any(doc_references_plugin_file(cleaned_docs[d], s) for d in live_docs)
    }
    reachable_scripts, script_literals = _walk_python_imports(
        repo_root, "scripts", script_files, direct_scripts, report
    )
    for orphan_script in sorted(set(script_files) - reachable_scripts):
        report.findings.append(
            AuditFinding("ORPHAN_SCRIPT", orphan_script, "not reachable from live docs or local imports")
        )
    return live_docs, reachable_scripts, script_literals


def _check_protocol_tags(
    repo_root: Path,
    cleaned_docs: dict[str, str],
    reachable_scripts: set[str],
    script_literals: dict[str, list[str]],
    cross_file_tags: frozenset[str],
    local_tags: frozenset[str],
    report: AuditReport,
) -> None:
    all_registered = cross_file_tags | local_tags
    locations: dict[str, set[str]] = {t: set() for t in all_registered}
    for rel, txt in cleaned_docs.items():
        for tag in sorted(extract_tags(txt)):
            if tag not in all_registered:
                report.findings.append(
                    AuditFinding("UNREGISTERED_TAG", rel, f"unregistered or drifted tag `{tag}`")
                )
            else:
                locations[tag].add(rel)

    for s in sorted(reachable_scripts):
        literals = script_literals.get(s)
        if literals is None:
            _, literals = parse_script_ast_detailed(repo_root / s)
        joined_literals = "\n".join(literals)
        for tag in all_registered:
            if tag in joined_literals:
                locations[tag].add(s)

    report.tag_locations = {t: sorted(files) for t, files in sorted(locations.items())}
    for tag in sorted(cross_file_tags):
        files = report.tag_locations[tag]
        if len(files) == 0:
            report.findings.append(
                AuditFinding("UNUSED_REGISTERED_TAG", "CROSS_FILE_TAGS", f"`{tag}` appears in 0 files")
            )
        elif len(files) < 2:
            report.findings.append(
                AuditFinding(
                    "DANGLING_CROSS_FILE_TAG",
                    files[0],
                    f"cross-file tag `{tag}` appears in only 1 file (missing other end)",
                )
            )
    for tag in sorted(local_tags):
        if len(report.tag_locations[tag]) == 0:
            report.findings.append(
                AuditFinding("UNUSED_REGISTERED_TAG", "LOCAL_TAGS", f"`{tag}` appears in 0 files")
            )


def _check_model_ssot(
    cleaned_docs: dict[str, str],
    raw_docs: dict[str, str],
    live_docs: list[str],
    report: AuditReport,
) -> None:
    models_rel = "references/agy-models.md"
    if models_rel not in cleaned_docs:
        return
    codenames = extract_model_codenames(cleaned_docs[models_rel])
    report.model_codenames = codenames
    if not codenames:
        report.findings.append(
            AuditFinding(
                "EMPTY_MODEL_TABLE",
                models_rel,
                "no concrete sub-model codenames extracted from model table (SSOT guard disabled)",
            )
        )
        return
    code_rx = re.compile(
        r"(?<![A-Za-z0-9_])(" + "|".join(re.escape(c) for c in codenames) + r")(?![A-Za-z0-9_])",
        re.IGNORECASE,
    )
    for rel in live_docs:
        if rel == models_rel:
            continue
        body_with_fm_and_fences = strip_html_comments(raw_docs[rel])
        hits = sorted({m.lower() for m in code_rx.findall(body_with_fm_and_fences)})
        if hits:
            report.findings.append(
                AuditFinding(
                    "HARDCODED_MODEL_NAME",
                    rel,
                    f"concrete sub-model codename(s) {hits} belong only in `{models_rel}`",
                )
            )


def _check_readme_and_budget(
    repo_root: Path,
    skill_set: set[str],
    raw_docs: dict[str, str],
    live_docs: list[str],
    max_reachable_chars: int,
    report: AuditReport,
) -> None:
    readme_path = repo_root / "README.md"
    if readme_path.is_file():
        readme_raw = readme_path.read_text(encoding="utf-8")
        readme_body, readme_unclosed = preprocess_doc(readme_raw)
        if readme_unclosed:
            report.findings.append(
                AuditFinding("UNCLOSED_CODE_FENCE", "README.md", "fenced code block never closed before EOF")
            )
        body_skills = extract_skill_mentions(readme_body)
        for unknown in sorted(body_skills - skill_set):
            report.findings.append(
                AuditFinding("UNKNOWN_SKILL_REF", "README.md", f"references unknown skill `{unknown}`")
            )
        for missing in sorted(skill_set - body_skills):
            report.findings.append(
                AuditFinding("MISSING_README_SKILL", "README.md", f"skill `{missing}` missing from README prose/table")
            )
        mermaid_blocks = extract_mermaid_blocks(readme_raw)
        if mermaid_blocks:
            mermaid_skills: set[str] = set()
            for blk in mermaid_blocks:
                active_lines: list[str] = []
                for ln_no, ln in enumerate(blk.splitlines(), 1):
                    s = ln.strip()
                    if not s or s.startswith("%%"):
                        continue
                    active_lines.append(ln)
                    if s.count('"') % 2 != 0:
                        report.findings.append(
                            AuditFinding(
                                "BROKEN_MERMAID_SYNTAX",
                                "README.md",
                                f"unbalanced double quotes in mermaid block line {ln_no}: {s[:60]}",
                            )
                        )
                mermaid_skills.update(extract_skill_mentions("\n".join(active_lines)))
            for unknown in sorted(mermaid_skills - skill_set):
                report.findings.append(
                    AuditFinding("UNKNOWN_SKILL_REF", "README.md", f"mermaid references unknown skill `{unknown}`")
                )
            for missing in sorted(skill_set - mermaid_skills):
                report.findings.append(
                    AuditFinding(
                        "MISSING_README_MERMAID_SKILL",
                        "README.md",
                        f"skill `{missing}` missing from README Mermaid flowchart",
                    )
                )

    report.reachable_doc_chars = sum(
        normalized_char_count(strip_html_comments(raw_docs[d])) for d in live_docs
    )
    if max_reachable_chars > 0 and report.reachable_doc_chars > max_reachable_chars:
        report.findings.append(
            AuditFinding(
                "DOC_BUDGET_EXCEEDED",
                "DOC_DIRS",
                (
                    f"reachable normalized doc chars {report.reachable_doc_chars:,} exceeds ceiling "
                    f"{max_reachable_chars:,} (trim prose or explicitly update ceiling with human approval)"
                ),
            )
        )


def _check_provisional_cap(
    raw_docs: dict[str, str],
    live_docs: list[str],
    max_provisional_clauses: int,
    report: AuditReport,
) -> None:
    """Enforce agentic-eval concurrent Provisional slot cap across live docs (no stacking)."""
    hits: list[str] = []
    for rel in sorted(live_docs):
        raw = raw_docs[rel]
        no_fences, _ = strip_fenced_code(raw)
        comment_count = sum(
            1 for c in extract_html_comments(no_fences) if _PROVISIONAL_COMMENT_RE.match(c)
        )
        for _ in range(comment_count):
            hits.append(rel)
        if _VISIBLE_PROVISIONAL_HEADING_RE.search(strip_inline_code(strip_html_comments(no_fences))):
            report.findings.append(
                AuditFinding(
                    "VISIBLE_PROVISIONAL_HEADING",
                    rel,
                    "visible `(Provisional)` heading pollutes instruction prose; use `<!-- Provisional: ... -->` or graduate",
                )
            )
    report.provisional_clauses = hits
    if max_provisional_clauses >= 0 and len(hits) > max_provisional_clauses:
        report.findings.append(
            AuditFinding(
                "PROVISIONAL_CAP_EXCEEDED",
                "DOC_DIRS",
                (
                    f"concurrent Provisional clauses {len(hits)} exceeds cap {max_provisional_clauses} "
                    f"({', '.join(hits)}); graduate or delete stale clauses before adding new ones"
                ),
            )
        )


def _check_hooks_wiring(repo_root: Path, report: AuditReport) -> None:
    hooks_json_path = repo_root / "hooks.json"
    hooks_dir = repo_root / "hooks"
    hooks_dir_resolved = hooks_dir.resolve()
    hook_all_files = (
        sorted(
            _rel(p, repo_root)
            for p in hooks_dir.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and p.suffix.lower() != ".pyc"
        )
        if hooks_dir.exists()
        else []
    )
    hook_py_files = [p for p in hook_all_files if p.endswith(".py")]
    direct_hook_scripts: set[str] = set()

    if hooks_json_path.is_file():
        try:
            hooks_data = json.loads(hooks_json_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            report.findings.append(
                AuditFinding("INVALID_HOOKS_JSON", "hooks.json", f"cannot parse JSON: {exc}")
            )
            hooks_data = None
        if hooks_data is not None and not isinstance(hooks_data, dict):
            report.findings.append(
                AuditFinding("INVALID_HOOKS_JSON", "hooks.json", "top-level value must be a JSON object")
            )
            hooks_data = None
        if isinstance(hooks_data, dict):
            commands: list[str] = []

            def _collect_handler(ctx: str, h: object) -> None:
                if not isinstance(h, dict):
                    report.findings.append(
                        AuditFinding("INVALID_HOOKS_JSON", "hooks.json", f"`{ctx}` handler must be an object")
                    )
                    return
                htype = h.get("type", "command")
                if htype != "command":
                    report.findings.append(
                        AuditFinding("INVALID_HOOKS_JSON", "hooks.json", f"`{ctx}` unsupported handler type `{htype}`")
                    )
                    return
                cmd_val = h.get("command")
                if not isinstance(cmd_val, str) or not cmd_val.strip():
                    report.findings.append(
                        AuditFinding("INVALID_HOOKS_JSON", "hooks.json", f"`{ctx}` handler missing non-empty `command`")
                    )
                    return
                commands.append(cmd_val)

            for hook_name, spec in hooks_data.items():
                if not isinstance(spec, dict):
                    report.findings.append(
                        AuditFinding("INVALID_HOOKS_JSON", "hooks.json", f"hook `{hook_name}` must be an object")
                    )
                    continue
                for unknown_key in sorted(set(spec.keys()) - _ALLOWED_HOOK_SPEC_KEYS):
                    report.findings.append(
                        AuditFinding(
                            "INVALID_HOOKS_JSON",
                            "hooks.json",
                            f"hook `{hook_name}` has unknown key `{unknown_key}`",
                        )
                    )
                if "enabled" in spec and not isinstance(spec["enabled"], bool):
                    report.findings.append(
                        AuditFinding(
                            "INVALID_HOOKS_JSON",
                            "hooks.json",
                            f"hook `{hook_name}.enabled` must be a boolean",
                        )
                    )
                for ev in _FLAT_HOOK_EVENTS:
                    handlers = spec.get(ev)
                    if handlers is None:
                        continue
                    if not isinstance(handlers, list):
                        report.findings.append(
                            AuditFinding("INVALID_HOOKS_JSON", "hooks.json", f"`{hook_name}.{ev}` must be a list")
                        )
                        continue
                    for h in handlers:
                        _collect_handler(f"{hook_name}.{ev}", h)
                for ev in _GROUPED_HOOK_EVENTS:
                    groups = spec.get(ev)
                    if groups is None:
                        continue
                    if not isinstance(groups, list):
                        report.findings.append(
                            AuditFinding("INVALID_HOOKS_JSON", "hooks.json", f"`{hook_name}.{ev}` must be a list")
                        )
                        continue
                    for g in groups:
                        if not isinstance(g, dict) or not isinstance(g.get("hooks"), list):
                            report.findings.append(
                                AuditFinding("INVALID_HOOKS_JSON", "hooks.json", f"`{hook_name}.{ev}` group missing `hooks` list")
                            )
                            continue
                        if "matcher" in g and not isinstance(g["matcher"], str):
                            report.findings.append(
                                AuditFinding("INVALID_HOOKS_JSON", "hooks.json", f"`{hook_name}.{ev}` matcher must be a string")
                            )
                        for h in g["hooks"]:
                            _collect_handler(f"{hook_name}.{ev}", h)

            for cmd in commands:
                parts = [p.strip() for p in cmd.split("||")]
                if parts and _PY3_FIRST_SEGMENT_RE.match(parts[0]):
                    report.findings.append(
                        AuditFinding(
                            "HOOK_PYTHON3_BEFORE_PYTHON",
                            "hooks.json",
                            f"`python3` leads command `{cmd}` (hits WindowsApps stub; put `python` first)",
                        )
                    )
                for sub in _HOOK_SCRIPT_REF_RE.findall(cmd):
                    cleaned_sub = sub.replace("\\", "/").rstrip("/.,;)\"'")
                    if not cleaned_sub:
                        report.findings.append(
                            AuditFinding("BROKEN_HOOK_SCRIPT", "hooks.json", f"empty hook script path in `{cmd}`")
                        )
                        continue
                    target = (hooks_dir / cleaned_sub).resolve()
                    if not (
                        hooks_dir.exists()
                        and target.is_relative_to(hooks_dir_resolved)
                        and target.is_relative_to(repo_root)
                        and target.is_file()
                    ):
                        report.findings.append(
                            AuditFinding(
                                "BROKEN_HOOK_SCRIPT",
                                "hooks.json",
                                f"missing or out-of-bounds hook script `hooks/{cleaned_sub}`",
                            )
                        )
                    else:
                        direct_hook_scripts.add(_rel(target, repo_root))

    reachable_hook_scripts, _ = _walk_python_imports(
        repo_root, "hooks", hook_py_files, direct_hook_scripts, report
    )
    for orphan_hook in sorted(set(hook_all_files) - reachable_hook_scripts):
        report.findings.append(
            AuditFinding("ORPHAN_HOOK_SCRIPT", orphan_hook, "not referenced by hooks.json or local hook imports")
        )


def analyze_plugin(
    repo_root: Path,
    *,
    cross_file_tags: frozenset[str] = CROSS_FILE_TAGS,
    local_tags: frozenset[str] = LOCAL_TAGS,
    allowed_cycles: frozenset[frozenset[str]] = ALLOWED_SKILL_CYCLES,
    max_reachable_chars: int = MAX_REACHABLE_DOC_CHARS,
    max_provisional_clauses: int = MAX_PROVISIONAL_CLAUSES,
) -> AuditReport:
    report = AuditReport(
        cross_file_tags=cross_file_tags,
        max_reachable_chars=max_reachable_chars,
        max_provisional_clauses=max_provisional_clauses,
    )
    repo_root = repo_root.resolve()
    skills_dir = repo_root / "skills"
    refs_dir = repo_root / "references"
    scripts_dir = repo_root / "scripts"
    assets_dir = repo_root / "assets"

    skills = sorted(p.parent.name for p in skills_dir.glob("*/SKILL.md")) if skills_dir.exists() else []
    skill_set = set(skills)
    ref_files = sorted(_rel(p, repo_root) for p in refs_dir.rglob("*.md")) if refs_dir.exists() else []
    script_files = (
        sorted(
            _rel(p, repo_root)
            for p in scripts_dir.rglob("*.py")
            if "__pycache__" not in p.parts
        )
        if scripts_dir.exists()
        else []
    )
    asset_files = sorted(_rel(p, repo_root) for p in assets_dir.rglob("*.md")) if assets_dir.exists() else []

    raw_docs: dict[str, str] = {}
    cleaned_docs: dict[str, str] = {}
    for d in DOC_DIRS:
        base = repo_root / d
        if base.exists():
            for p in sorted(base.rglob("*.md")):
                rel = _rel(p, repo_root)
                raw_txt = p.read_text(encoding="utf-8")
                raw_docs[rel] = raw_txt
                cleaned, unclosed = preprocess_doc(raw_txt)
                cleaned_docs[rel] = cleaned
                if unclosed:
                    report.findings.append(
                        AuditFinding("UNCLOSED_CODE_FENCE", rel, "fenced code block never closed before EOF")
                    )

    report.skills = skills
    _check_routing_and_paths(repo_root, cleaned_docs, skill_set, report)
    _check_skills_and_cycles(skills, skill_set, cleaned_docs, ref_files, script_files, allowed_cycles, report)
    live_docs, reachable_scripts, script_literals = _check_reachability(
        repo_root, cleaned_docs, asset_files, ref_files, script_files, report
    )
    _check_protocol_tags(
        repo_root, cleaned_docs, reachable_scripts, script_literals, cross_file_tags, local_tags, report
    )
    _check_model_ssot(cleaned_docs, raw_docs, live_docs, report)
    _check_readme_and_budget(repo_root, skill_set, raw_docs, live_docs, max_reachable_chars, report)
    _check_provisional_cap(raw_docs, live_docs, max_provisional_clauses, report)
    _check_hooks_wiring(repo_root, report)
    return report


def format_wiring_graph(report: AuditReport) -> str:
    lines: list[str] = ["=== Kratos Plugin Wiring Topology ==="]
    lines.append("\n[Skills -> Next Skills | Refs / Cards | Scripts]")
    for skill, info in report.skill_edges.items():
        nxt = ", ".join(info["skills"]) or "-"
        refs = ", ".join(Path(r).name for r in info["refs"]) or "-"
        scripts = ", ".join(Path(s).name for s in info["scripts"]) or "-"
        lines.append(f"  {skill:18s} | next: {nxt:28s} | refs: {refs} | scripts: {scripts}")

    cycles = [sorted(c) for c in report.cycles]
    lines.append(f"\n[Skill Cycles] {cycles}")

    lines.append("\n[Protocol Tags (Dynamically Scanned)]")
    for tag, files in report.tag_locations.items():
        scope = "cross" if tag in report.cross_file_tags else "local"
        short = ", ".join(
            Path(p).parent.name if p.endswith("SKILL.md") else Path(p).name for p in files
        )
        lines.append(f"  [{scope:5s}] {tag:36s} ({len(files)}) -> {short}")

    wm_flag = " [ABOVE WATERMARK]" if report.reachable_doc_chars > DOC_CHAR_WATERMARK else ""
    lines.append(
        f"\n[Doc Budget] {report.reachable_doc_chars:,} / {report.max_reachable_chars:,} "
        f"normalized reachable chars (watermark: {DOC_CHAR_WATERMARK:,}){wm_flag}"
    )
    lines.append(
        f"[Provisional Clauses] {len(report.provisional_clauses)} / {report.max_provisional_clauses}"
        + (f" ({', '.join(report.provisional_clauses)})" if report.provisional_clauses else "")
    )
    if report.model_codenames:
        lines.append(f"[Model SSOT Guard] {', '.join(report.model_codenames)}")
    return "\n".join(lines)
