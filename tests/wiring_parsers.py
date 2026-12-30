#!/usr/bin/env python3
"""Pure Markdown, Mermaid, model-table, and Python AST parsers for `tests/plugin_wiring.py`."""

from __future__ import annotations

import ast
from pathlib import Path
import re

# Non-protocol bracket syntax tokens legitimately appearing in Markdown templates/docs.
NON_TAG_TOKENS: frozenset[str] = frozenset(
    {
        "[ ]",
        "[x]",
        "[~]",
        "[R]",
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

_PARAM_TAG_RE = re.compile(r"^\[(red_lock|checkpoint): (?:<[^>]+>|[0-9a-f]{7,40})\]$")
_MERMAID_OPEN_RE = re.compile(r"^(`{3,})(?!.*`)[ \t]*mermaid\b|^((~{3,}))[ \t]*mermaid\b", re.IGNORECASE)
_MODEL_TABLE_ROW_RE = re.compile(r"^\|\s*(?:~~)?\*\*([^*|]+?)\*\*(?:~~)?")
_BROAD_MODEL_FAMILIES = frozenset({"Gemini", "Claude"})
_GENERIC_MODEL_WORDS = frozenset({"Orchestrator"})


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


def _iter_md_tokens(text: str):
    """Yield `(kind, start, end)` for CommonMark inline code spans (`code`) and HTML comments (`comment`)."""
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "`":
            j = i
            while j < n and text[j] == "`":
                j += 1
            ticks = j - i
            k = j
            found = -1
            while k < n:
                if text[k] == "\n":
                    break
                if text[k] == "`":
                    m = k
                    while m < n and text[m] == "`":
                        m += 1
                    if m - k == ticks:
                        found = m
                        break
                    k = m
                else:
                    k += 1
            if found != -1:
                yield ("code", i, found)
                i = found
                continue
            i = j
            continue
        if ch == "<" and text.startswith("<!--", i):
            end = text.find("-->", i + 4)
            if end != -1:
                yield ("comment", i, end + 3)
                i = end + 3
                continue
        i += 1


def strip_html_comments(text: str) -> str:
    """Strip bare HTML comments while preserving single/multi-backtick inline code spans."""
    out: list[str] = []
    pos = 0
    for kind, start, end in _iter_md_tokens(text):
        if kind == "comment":
            out.append(text[pos:start])
            pos = end
    out.append(text[pos:])
    return "".join(out)


def extract_html_comments(text: str) -> list[str]:
    """Return bare HTML comments while ignoring single/multi-backtick inline code spans."""
    return [text[s:e] for kind, s, e in _iter_md_tokens(text) if kind == "comment"]


def strip_inline_code(text: str) -> str:
    """Remove single/multi-backtick inline code spans while leaving bare prose and comments intact."""
    out: list[str] = []
    pos = 0
    for kind, start, end in _iter_md_tokens(text):
        if kind == "code":
            out.append(text[pos:start])
            pos = end
    out.append(text[pos:])
    return "".join(out)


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


def parse_script_ast_detailed(script_path: Path) -> tuple[list[tuple[int, str | None, list[str]]], list[str]]:
    """Return `(import_entries, string_literals)` where each import is `(level, module, names)`."""
    tree = ast.parse(script_path.read_text(encoding="utf-8"), filename=str(script_path))
    imports: list[tuple[int, str | None, list[str]]] = []
    literals: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((0, alias.name, []))
        elif isinstance(node, ast.ImportFrom):
            names = [alias.name for alias in node.names if alias.name != "*"]
            imports.append((node.level, node.module, names))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            literals.append(node.value)
    return imports, literals


def parse_script_ast(script_path: Path) -> tuple[set[str], list[str]]:
    """Legacy wrapper returning `(top_level_stems, string_literals)`."""
    entries, literals = parse_script_ast_detailed(script_path)
    stems: set[str] = set()
    for _level, mod, names in entries:
        if mod:
            stems.add(mod.split(".")[0])
        else:
            for name in names:
                stems.add(name.split(".")[0])
    return stems, literals


def build_module_index(py_files: list[str], base_dir: str) -> dict[str, str]:
    """Map dotted module names relative to `base_dir` to repo-relative POSIX paths."""
    prefix = f"{base_dir.rstrip('/')}/"
    mod_to_file: dict[str, str] = {}
    for rel in py_files:
        if not rel.startswith(prefix) or not rel.endswith(".py"):
            continue
        sub = rel[len(prefix) : -3]
        parts = [p for p in sub.split("/") if p]
        if not parts:
            continue
        if parts[-1] == "__init__":
            parts = parts[:-1]
            if not parts:
                continue
        mod_to_file[".".join(parts)] = rel
    return mod_to_file


def resolve_local_imports(
    cur_rel: str,
    base_dir: str,
    mod_to_file: dict[str, str],
    import_entries: list[tuple[int, str | None, list[str]]],
) -> tuple[set[str], list[str]]:
    """Resolve package-aware local imports under `base_dir` and reject out-of-bounds relative imports."""
    prefix = f"{base_dir.rstrip('/')}/"
    sub = cur_rel[len(prefix) :] if cur_rel.startswith(prefix) else cur_rel
    rel_parts = [p for p in sub.split("/") if p]
    cur_pkg_parts = rel_parts[:-1]

    resolved: set[str] = set()
    errors: list[str] = []

    def add_chain(dotted: str) -> None:
        segs = [s for s in dotted.split(".") if s]
        for idx in range(1, len(segs) + 1):
            cand = ".".join(segs[:idx])
            target = mod_to_file.get(cand)
            if target:
                resolved.add(target)

    for level, module, names in import_entries:
        if level == 0:
            if module:
                add_chain(module)
                for name in names:
                    add_chain(f"{module}.{name}")
            continue

        # Relative import (`level >= 1`):
        # Inside a subpackage (`cur_pkg_parts` non-empty), `scripts/` is `sys.path[0]` so
        # `cur_pkg_parts[0]` is the top-level package; `level > len(cur_pkg_parts)` crashes at runtime.
        # For top-level scripts (`cur_pkg_parts == []`), only `level == 1` (`from . import helper`) is tolerated.
        max_level = len(cur_pkg_parts) if cur_pkg_parts else 1
        if level > max_level:
            dots = "." * level
            mod_disp = f"{dots}{module or ''}"
            errors.append(
                f"relative import `{mod_disp}` escapes top-level package under `{base_dir}/` "
                f"(runtime ImportError when `{base_dir}/` is sys.path[0]; use absolute import instead)"
            )
            continue

        anchor = cur_pkg_parts[: len(cur_pkg_parts) - (level - 1)] if cur_pkg_parts else []
        base_parts = [*anchor, *(module.split(".") if module else [])]
        if base_parts:
            add_chain(".".join(base_parts))
        for name in names:
            add_chain(".".join([*base_parts, name]))

    return resolved, errors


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
        for tok in raw.split():
            if (
                tok != raw
                and len(tok) >= 4
                and re.search(r"[A-Za-z]", tok)
                and tok not in _BROAD_MODEL_FAMILIES
                and tok not in _GENERIC_MODEL_WORDS
            ):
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
