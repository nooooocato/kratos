#!/usr/bin/env python3
"""Zero-mirror static wiring & protocol-tag analyzer for the Kratos plugin.

Design invariants:
- Pure `analyze_plugin(repo_root)` works on both the real plugin and temp-dir fixtures.
- Zero hand-maintained file-path mirror tables: tag locations and wiring graphs are
  computed dynamically from actual docs and Python script ASTs.
- Reachability BFS from entry roots (`rules/`, `skills/`) blocks mutual orphan rings
  and orphan contagion across references, assets, and scripts.
- Path-aware & ASCII-boundary matching prevents `.work/recon.md` or HTML comments from
  faking live wiring.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
import json
from pathlib import Path
import re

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

# Non-protocol bracket syntax tokens legitimately appearing in Markdown templates/docs.
NON_TAG_TOKENS: frozenset[str] = frozenset(
    {
        "[ ]",
        "[x]",
        "[~]",
        "[:line]",
        "[a, b]",
        "[DEC-YYYYMMDD-XX]",
        "[path/or/module]",
    }
)

# Target-repo deployment path aliases for asset templates whose source filename differs.
ASSET_DEPLOY_ALIASES: dict[str, tuple[str, ...]] = {
    "knowledge_index.md": ("knowledge_index.md", "knowledge/index.md"),
}

# Normalized (whitespace-collapsed, newline-free) char budget across reachable DOC_DIRS docs
# (includes frontmatter & fenced code blocks so neither can hide token bloat).
DOC_CHAR_WATERMARK = 56_000
MAX_REACHABLE_DOC_CHARS = 62_000

_INLINE_OR_COMMENT_RE = re.compile(r"(`+)[^\n`]*?\1|<!--.*?-->", re.DOTALL)
_PARAM_TAG_RE = re.compile(r"^\[(red_lock|checkpoint): (?:<[^>]+>|[0-9a-f]{7,40})\]$")
_MERMAID_OPEN_RE = re.compile(r"^(`{3,})(?!.*`)[ \t]*mermaid\b|^((~{3,}))[ \t]*mermaid\b", re.IGNORECASE)
_MODEL_TABLE_ROW_RE = re.compile(r"^\|\s*(?:~~)?\*\*([^*|]+?)\*\*(?:~~)?")
_HOOK_SCRIPT_REF_RE = re.compile(
    r"""(?:^|[\s"'=;|&(])(?:\.[\\/]|(?:\$\{?PLUGIN_ROOT\}?|%PLUGIN_ROOT%)[\\/])?hooks[\\/]([A-Za-z0-9_./\\\-]+)"""
)
_PY3_FIRST_SEGMENT_RE = re.compile(r"""^(?:[("' ]*(?:/usr/bin/env\s+)?)python3\b""")
_PY_SEGMENT_RE = re.compile(r"""^(?:[("' ]*(?:/usr/bin/env\s+)?)python\b""")
_FLAT_HOOK_EVENTS = ("SessionStart", "PreInvocation", "PostInvocation", "Stop")
_GROUPED_HOOK_EVENTS = ("PreToolUse", "PostToolUse")
_ALLOWED_HOOK_SPEC_KEYS = frozenset({"enabled", *_FLAT_HOOK_EVENTS, *_GROUPED_HOOK_EVENTS})
_BROAD_MODEL_FAMILIES = frozenset({"Gemini", "Claude"})
_GENERIC_MODEL_WORDS = frozenset({"Orchestrator"})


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
    findings: list[AuditFinding] = field(default_factory=list)


def strip_frontmatter(text: str) -> str:
    return re.sub(r"^---\r?\n.*?\r?\n---\r?\n", "", text, count=1, flags=re.DOTALL)


def strip_fenced_code(text: str) -> tuple[str, bool]:
    """Remove CommonMark fenced code blocks (``` or ~~~); report if an unclosed fence hits EOF."""
    out: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip(" \t")
        if fence_char is None:
            # CommonMark: backtick fence info strings may NOT contain backticks (prevents ```code``` false fence).
            m = re.match(r"^(`{3,})(?!.*`)|^(~{3,})", stripped)
            if m:
                token = m.group(1) or m.group(2)
                fence_char = token[0]
                fence_len = len(token)
                continue
            out.append(line)
        else:
            if re.match(rf"^{re.escape(fence_char)}{{{fence_len},}}[ \t]*\r?\n?$", stripped):
                fence_char = None
                fence_len = 0
    return "".join(out), fence_char is not None


def strip_html_comments(text: str) -> str:
    """Strip bare HTML comments while preserving inline code spans like `` `<!-- ... -->` ``."""
    return _INLINE_OR_COMMENT_RE.sub(lambda m: m.group(0) if m.group(1) else "", text)


def preprocess_doc(text: str) -> tuple[str, bool]:
    """Strip frontmatter, fenced code blocks, and bare HTML comments."""
    no_fm = strip_frontmatter(text)
    no_fences, unclosed = strip_fenced_code(no_fm)
    return strip_html_comments(no_fences), unclosed


def strip_markdown_links(text: str) -> str:
    """Remove standard Markdown links `[label](url)` where bare URL destinations have no spaces."""
    return re.sub(r"\[[^\]\n]+\]\([^\s)\n]+\)", "", text)


def normalize_tag(raw: str) -> str | None:
    cleaned = raw.replace(r"\]", "]")
    if cleaned in NON_TAG_TOKENS:
        return None
    if re.match(r"^\[\s*-[a-zA-Z]\s+", cleaned):
        return None  # POSIX shell test bracket like `[ -e "$p" ]`
    m = _PARAM_TAG_RE.match(cleaned)
    if m:
        return f"[{m.group(1)}]"
    return cleaned


def extract_outer_brackets(text: str) -> list[str]:
    """Extract outermost balanced `[...]` spans per line (catching nested `[OUTER [x]]` drifts)."""
    spans: list[str] = []
    for line in text.splitlines():
        depth = 0
        start = -1
        for i, ch in enumerate(line):
            if ch == "[":
                if depth == 0:
                    if i > 0 and line[i - 1] == "#":
                        continue  # Rust attribute `#[...]`
                    start = i
                depth += 1
            elif ch == "]" and depth > 0:
                if i > 0 and line[i - 1] == "\\":
                    continue  # regex-escaped `\]`
                depth -= 1
                if depth == 0 and start >= 0:
                    spans.append(line[start : i + 1])
                    start = -1
    return spans


def extract_tags(cleaned_doc: str) -> set[str]:
    """Extract both backticked and bare protocol [TAG]s from preprocessed doc text."""
    stripped = strip_markdown_links(cleaned_doc)
    tags: set[str] = set()
    for raw in extract_outer_brackets(stripped):
        norm = normalize_tag(raw)
        if norm is not None:
            tags.add(norm)
    return tags


def extract_skill_mentions(cleaned_doc: str) -> set[str]:
    """Extract `kratos-*` skill names (supporting `/kratos-*`, CJK adjacency, and typo catching)."""
    # Exclude filesystem scratch paths like `/tmp/kratos-council-<id>` or `%TEMP%\kratos-tmp-1`,
    # while allowing standalone slash commands like `/kratos-work` and CJK-adjacent `转交kratos-foo`.
    pattern = r"(?<![A-Za-z0-9_.\-]/)(?<![A-Za-z0-9_\-\\])kratos-[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*(?![A-Za-z0-9_\-])(?!-<)"
    return set(re.findall(pattern, cleaned_doc))


def doc_references_plugin_file(cleaned_doc: str, rel_posix: str) -> bool:
    """Return True if `cleaned_doc` references plugin file `rel_posix` (not `.work/<name>`)."""
    name = Path(rel_posix).name
    parts = Path(rel_posix).parts
    suffixes = ["/".join(parts[i:]) for i in range(len(parts) - 1)]
    for suffix in suffixes:
        if re.search(rf"(?<![A-Za-z0-9_\-]){re.escape(suffix)}(?![A-Za-z0-9_\-])", cleaned_doc):
            return True
    # Bare filename mention NOT preceded by `/` or `\` or ASCII identifier chars
    return bool(re.search(rf"(?<![/\\A-Za-z0-9_\-]){re.escape(name)}(?![A-Za-z0-9_\-])", cleaned_doc))


def doc_references_asset(cleaned_doc: str, asset_rel: str) -> bool:
    """Return True if `cleaned_doc` references asset template `asset_rel` (ignoring `.work/`)."""
    name = Path(asset_rel).name
    aliases = ASSET_DEPLOY_ALIASES.get(name, (name,))
    for alias in aliases:
        if re.search(
            rf"(?<![A-Za-z0-9_.\-])(?<!\.work/){re.escape(alias)}(?![A-Za-z0-9_\-])",
            cleaned_doc,
        ):
            return True
    return False


def parse_script_ast(script_path: Path) -> tuple[set[str], list[str]]:
    """Return `(imported_module_stems, string_literals)` from a Python script via AST."""
    tree = ast.parse(script_path.read_text(encoding="utf-8"), filename=str(script_path))
    imports: set[str] = set()
    literals: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imports.add(node.module.split(".")[0])
            else:
                for alias in node.names:
                    imports.add(alias.name.split(".")[0])
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            literals.append(node.value)
    return imports, literals


def find_skill_cycles(edges: dict[str, list[str]]) -> list[frozenset[str]]:
    cycles: set[frozenset[str]] = set()
    nodes = sorted(edges)

    def dfs(start: str, cur: str, path: list[str]) -> None:
        for nxt in edges.get(cur, ()):
            if nxt == start and len(path) >= 2:
                cycles.add(frozenset(path))
            elif nxt > start and nxt not in path:
                dfs(start, nxt, [*path, nxt])

    for node in nodes:
        dfs(node, node, [node])
    return sorted(cycles, key=lambda c: (len(c), sorted(c)))


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def extract_model_codenames(agy_models_text: str) -> list[str]:
    """Dynamically extract concrete sub-model codenames from the primary model table in agy-models.md."""
    codenames: set[str] = set()
    in_first_table = False
    for line in agy_models_text.splitlines():
        s = line.strip()
        if s.startswith("|"):
            in_first_table = True
        elif in_first_table:
            break
        if not in_first_table:
            continue
        m = _MODEL_TABLE_ROW_RE.match(s)
        if not m:
            continue
        full = m.group(1).strip()
        raw = re.sub(r"\s*[\(（][^\)）]*[\)）]", "", full).strip()
        for fam in _BROAD_MODEL_FAMILIES:
            if raw.startswith(f"{fam} "):
                raw = raw[len(fam) + 1 :].strip()
        if not raw or raw in _BROAD_MODEL_FAMILIES or raw in _GENERIC_MODEL_WORDS:
            continue
        codenames.add(raw)
        # Also catch versionless partner tier names like "Opus" / "Sonnet" from "Opus 5.5" or "5.5 Opus"
        for tok in raw.split():
            if tok != raw and len(tok) >= 4 and re.search(r"[A-Za-z]", tok) and tok not in _BROAD_MODEL_FAMILIES and tok not in _GENERIC_MODEL_WORDS:
                codenames.add(tok)
    return sorted(codenames)


def extract_mermaid_blocks(readme_text: str) -> list[str]:
    """Extract ```mermaid and ~~~mermaid blocks while ignoring HTML-commented blocks."""
    visible = strip_html_comments(readme_text)
    blocks: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    in_mermaid = False
    buf: list[str] = []
    for line in visible.splitlines(keepends=True):
        stripped = line.lstrip(" \t")
        if fence_char is None:
            m_merm = _MERMAID_OPEN_RE.match(stripped)
            if m_merm:
                tok = m_merm.group(1) or m_merm.group(2)
                fence_char = tok[0]
                fence_len = len(tok)
                in_mermaid = True
                buf = []
                continue
            m_any = re.match(r"^(`{3,})(?!.*`)|^(~{3,})", stripped)
            if m_any:
                tok = m_any.group(1) or m_any.group(2)
                fence_char = tok[0]
                fence_len = len(tok)
                in_mermaid = False
        else:
            if re.match(rf"^{re.escape(fence_char)}{{{fence_len},}}[ \t]*\r?\n?$", stripped):
                if in_mermaid:
                    blocks.append("".join(buf))
                fence_char = None
                fence_len = 0
                in_mermaid = False
                buf = []
            elif in_mermaid:
                buf.append(line)
    return blocks


def normalized_char_count(text: str) -> int:
    """Count characters after collapsing all whitespace/newlines (formatting-neutral)."""
    collapsed = re.sub(r"\s+", " ", text).strip()
    return len(collapsed)


def analyze_plugin(
    repo_root: Path,
    *,
    cross_file_tags: frozenset[str] = CROSS_FILE_TAGS,
    local_tags: frozenset[str] = LOCAL_TAGS,
    allowed_cycles: frozenset[frozenset[str]] = ALLOWED_SKILL_CYCLES,
    max_reachable_chars: int = MAX_REACHABLE_DOC_CHARS,
) -> AuditReport:
    report = AuditReport(
        cross_file_tags=cross_file_tags,
        max_reachable_chars=max_reachable_chars,
    )
    root_resolved = repo_root.resolve()
    repo_root = root_resolved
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

    # 1. Master adapter routing completeness & unknown skill references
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

    # 2. Explicit <plugin_dir>/... paths must stay inside repo_root and match file/dir kind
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
            in_bounds = target.is_relative_to(root_resolved) and target != root_resolved
            kind_ok = target.is_dir() if is_dir_ref else target.is_file()
            if not (in_bounds and kind_ok):
                report.findings.append(
                    AuditFinding("BROKEN_PLUGIN_PATH", rel, f"invalid or missing `<plugin_dir>/{subpath}`")
                )

    # 3. Skill body transition graph (post-frontmatter!) & cycle check
    for skill in skills:
        rel = f"skills/{skill}/SKILL.md"
        body = cleaned_docs[rel]
        next_skills = sorted(s for s in extract_skill_mentions(body) if s != skill and s in skill_set)
        used_refs = sorted(r for r in ref_files if doc_references_plugin_file(body, r))
        used_scripts = sorted(s for s in script_files if doc_references_plugin_file(body, s))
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

    # 4. Entry-rooted BFS reachability across assets -> references -> scripts (blocks orphan rings & contagion)
    entry_docs = [rel for rel in cleaned_docs if rel.startswith(("rules/", "skills/"))]

    # 4a. Assets reachable from rules/ + skills/, then transitively across other assets (excluding self)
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

    # 4b. References reachable from rules/ + skills/ + reachable_assets, then transitively across refs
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

    # 4c. Scripts reachable from live docs only (never from orphan refs/assets!), plus local AST imports
    live_docs = entry_docs + sorted(reachable_assets) + sorted(reachable_refs)
    direct_scripts = {
        s
        for s in script_files
        if any(doc_references_plugin_file(cleaned_docs[d], s) for d in live_docs)
    }
    reachable_scripts = set(direct_scripts)
    script_queue = list(direct_scripts)
    script_literals: dict[str, list[str]] = {}
    by_stem = {Path(s).stem: s for s in script_files}
    while script_queue:
        cur = script_queue.pop()
        imports, literals = parse_script_ast(repo_root / cur)
        script_literals[cur] = literals
        for mod in imports:
            target = by_stem.get(mod)
            if target and target not in reachable_scripts:
                reachable_scripts.add(target)
                script_queue.append(target)
    for orphan_script in sorted(set(script_files) - reachable_scripts):
        report.findings.append(
            AuditFinding("ORPHAN_SCRIPT", orphan_script, "not reachable from live docs or local imports")
        )

    # 5. Dynamic protocol tag scanning (backticked + bare prose in docs; AST string literals in live scripts)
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
            _, literals = parse_script_ast(repo_root / s)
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

    # 6. Zero-mirror sub-model codename guard (concrete codenames stay inside references/agy-models.md)
    models_rel = "references/agy-models.md"
    if models_rel in cleaned_docs:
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
        else:
            code_rx = re.compile(
                r"(?<![A-Za-z0-9_])(" + "|".join(re.escape(c) for c in codenames) + r")(?![A-Za-z0-9_])",
                re.IGNORECASE,
            )
            for rel in live_docs:
                if rel == models_rel:
                    continue
                # Scan full raw text (including YAML frontmatter & fenced code blocks; strip only HTML comments)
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

    # 7. README.md static skill coverage, unknown-skill & Mermaid syntax sanity (optional)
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

    # 8. Formatting-neutral reachable doc budget (includes frontmatter & code fences; strips HTML comments)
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

    # 9. Optional hooks.json wiring, Windows python3-stub order guard, and hooks/ orphan check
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
                        and target.is_relative_to(root_resolved)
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
                        direct_hook_scripts.add(_rel(target, root_resolved))

    reachable_hook_scripts = set(direct_hook_scripts)
    hook_queue = [s for s in direct_hook_scripts if s.endswith(".py")]
    hook_by_stem = {Path(s).stem: s for s in hook_py_files}
    while hook_queue:
        cur = hook_queue.pop()
        imports, _ = parse_script_ast(repo_root / cur)
        for mod in imports:
            target_mod = hook_by_stem.get(mod)
            if target_mod and target_mod not in reachable_hook_scripts:
                reachable_hook_scripts.add(target_mod)
                hook_queue.append(target_mod)
    for orphan_hook in sorted(set(hook_all_files) - reachable_hook_scripts):
        report.findings.append(
            AuditFinding("ORPHAN_HOOK_SCRIPT", orphan_hook, "not referenced by hooks.json or local hook imports")
        )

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
    if report.model_codenames:
        lines.append(f"[Model SSOT Guard] {', '.join(report.model_codenames)}")
    return "\n".join(lines)
