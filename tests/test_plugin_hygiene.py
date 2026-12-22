#!/usr/bin/env python3
"""Structural hygiene & static wiring analyzer for the Kratos plugin.

Checks manifest/frontmatter, skill routing completeness, cross-file references
(skills, specialist cards, scripts, asset templates), orphan detection, skill
transition reachability, and canonical protocol [TAG] producer/consumer wiring.

Run as unit tests:
    python -B -m unittest tests/test_plugin_hygiene.py -v

Print live 1-screen wiring topology:
    python -B tests/test_plugin_hygiene.py --graph
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
DOC_DIRS = ("rules", "skills", "references", "assets")

# Single source of truth for Kratos protocol tags and their producer/consumer wiring.
# Every new protocol tag MUST be registered here (prefer [UPPER_SNAKE] for new internal tags).
TAG_REGISTRY: dict[str, dict[str, tuple[str, ...]]] = {
    "[red_lock]": {
        "producers": (
            "assets/PROTOCOL.md",
            "skills/kratos-work/SKILL.md",
            "skills/kratos-review/SKILL.md",
            "references/specialists/red-tester.md",
            "references/specialists/integrator.md",
            "references/swarm-scheduler.md",
        ),
        "consumers": (
            "assets/PROTOCOL.md",
            "skills/kratos-review/SKILL.md",
            "references/specialists/e2a-verifier.md",
        ),
    },
    "[checkpoint]": {
        "producers": (
            "assets/PROTOCOL.md",
            "skills/kratos-work/SKILL.md",
            "skills/kratos-review/SKILL.md",
        ),
        "consumers": (
            "assets/PROTOCOL.md",
            "skills/kratos-track/SKILL.md",
            "skills/kratos-review/SKILL.md",
        ),
    },
    "[TEST_DISPUTE]": {
        "producers": (
            "assets/PROTOCOL.md",
            "skills/kratos-work/SKILL.md",
            "skills/kratos-review/SKILL.md",
            "references/specialists/integrator.md",
            "references/swarm-scheduler.md",
        ),
        "consumers": (
            "assets/PROTOCOL.md",
            "references/specialists/e2a-verifier.md",
        ),
    },
    "[CONTRACT_MUTATION]": {
        "producers": ("references/specialists/e2a-verifier.md",),
        "consumers": ("skills/kratos-review/SKILL.md",),
    },
    "[DEGRADED: same-session red tests]": {
        "producers": (
            "assets/PROTOCOL.md",
            "references/specialists/red-tester.md",
        ),
        "consumers": (
            "assets/PROTOCOL.md",
            "skills/kratos-review/SKILL.md",
            "references/specialists/e2a-verifier.md",
        ),
    },
    "[DEGRADED: same-session review]": {
        "producers": (
            "assets/PROTOCOL.md",
            "rules/kratos_adapter.md",
            "references/specialists/e2a-verifier.md",
        ),
        "consumers": (
            "assets/PROTOCOL.md",
            "skills/kratos-review/SKILL.md",
        ),
    },
    "[DEGRADED: same-session council]": {
        "producers": ("skills/kratos-council/SKILL.md",),
        "consumers": ("skills/kratos-council/SKILL.md",),
    },
    "[DEGRADED]": {
        "producers": ("assets/PROTOCOL.md", "skills/kratos-council/SKILL.md"),
        "consumers": ("assets/PROTOCOL.md",),
    },
    "[partial-pass: unresolved]": {
        "producers": ("references/specialists/integrator.md",),
        "consumers": ("references/swarm-scheduler.md",),
    },
    "[Live]": {
        "producers": (
            "skills/kratos-setup/SKILL.md",
            "assets/product.md",
            "assets/journeys.md",
        ),
        "consumers": ("assets/PROTOCOL.md",),
    },
    "[Horizon]": {
        "producers": ("assets/PROTOCOL.md", "assets/product-ambitions.md"),
        "consumers": ("assets/PROTOCOL.md", "skills/kratos-track/SKILL.md"),
    },
    "[Verified]": {
        "producers": (
            "references/specialists/librarian.md",
            "skills/kratos-spike/SKILL.md",
            "skills/kratos-hillclimb/SKILL.md",
        ),
        "consumers": ("assets/knowledge_index.md",),
    },
    "[External]": {
        "producers": ("references/specialists/librarian.md",),
        "consumers": ("references/specialists/librarian.md",),
    },
    "[Stale?]": {
        "producers": ("scripts/drift_radar.py", "references/specialists/librarian.md"),
        "consumers": ("skills/kratos-track/SKILL.md", "skills/kratos-review/SKILL.md"),
    },
    "[TBD: bootstrap]": {
        "producers": ("assets/PROTOCOL.md", "skills/kratos-setup/SKILL.md"),
        "consumers": (
            "assets/PROTOCOL.md",
            "scripts/protocol_gates.py",
            "references/specialists/e2a-verifier.md",
        ),
    },
    "[真 Bug]": {
        "producers": ("references/specialists/playtester.md",),
        "consumers": ("skills/kratos-review/SKILL.md",),
    },
    "[未定义 UB]": {
        "producers": ("references/specialists/playtester.md",),
        "consumers": ("assets/PROTOCOL.md", "skills/kratos-review/SKILL.md"),
    },
    "[体验摩擦]": {
        "producers": ("references/specialists/playtester.md",),
        "consumers": ("assets/PROTOCOL.md", "skills/kratos-review/SKILL.md"),
    },
    "[R1_DONE]": {
        "producers": ("references/specialists/council-rules.md",),
        "consumers": ("references/specialists/council-rules.md",),
    },
    "[KILL_SWITCH_HIT]": {
        "producers": ("skills/kratos-council/SKILL.md",),
        "consumers": ("skills/kratos-council/SKILL.md",),
    },
    "[GRADUATED_TO_CI]": {
        "producers": ("skills/kratos-council/SKILL.md",),
        "consumers": ("skills/kratos-council/SKILL.md",),
    },
    "[BOUNCE_BACK]": {
        "producers": ("skills/kratos-council/SKILL.md",),
        "consumers": ("skills/kratos-council/SKILL.md",),
    },
}

# Syntax / template tokens inside backticks that are NOT protocol tags.
NON_TAG_TOKENS = frozenset(
    {
        "[ ]",
        "[x]",
        "[~]",
        "[:line]",
        "[a, b]",
        "[cfg(test)]",
        "[DEC-YYYYMMDD-XX]",
        "[path/or/module]",
        "[slug.md]",
        "[vulkan-sync2.md]",
    }
)

# Asset filename aliases used when deployed into a target repo.
ASSET_ALIASES: dict[str, tuple[str, ...]] = {
    "knowledge_index.md": ("knowledge_index.md", "knowledge/index.md"),
}

# Expected intentional bidirectional transitions in the Kratos skill workflow.
ALLOWED_SKILL_CYCLES: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"kratos-work", "kratos-review"}),
        frozenset({"kratos-work", "kratos-hillclimb"}),
        frozenset({"kratos-track", "kratos-spike"}),
    }
)


def rel_posix(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def parse_frontmatter(text: str) -> dict[str, str]:
    match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", text, re.DOTALL)
    if not match:
        return {}
    fields: dict[str, str] = {}
    current_key: str | None = None
    buf: list[str] = []

    def flush() -> None:
        if current_key is not None:
            fields[current_key] = " ".join(part.strip() for part in buf if part.strip()).strip()

    for line in match.group(1).splitlines():
        if not line.strip():
            continue
        if not line.startswith((" ", "\t")) and ":" in line:
            flush()
            key, val = line.split(":", 1)
            current_key = key.strip()
            val = val.strip()
            buf = [] if val in (">", ">-", "|", "|-") else [val.strip("\"'")]
        elif current_key is not None:
            buf.append(line.strip())
    flush()
    return fields


def iter_doc_files() -> list[Path]:
    files: list[Path] = []
    for d in DOC_DIRS:
        base = REPO_ROOT / d
        if base.exists():
            files.extend(sorted(base.rglob("*.md")))
    return files


def normalize_tag(raw: str) -> str | None:
    cleaned = raw.replace(r"\]", "]")
    if cleaned in NON_TAG_TOKENS:
        return None
    if re.match(r"^\[\s*-[a-zA-Z]\s+", cleaned):
        return None  # POSIX shell test expression like `[ -e "$p" ]`
    if re.match(r"^\[red_lock\s*:", cleaned):
        return "[red_lock]"
    if re.match(r"^\[checkpoint\s*:", cleaned):
        return "[checkpoint]"
    return cleaned


def extract_tags(text: str) -> set[str]:
    stripped = re.sub(r"\[[^\]]+\]\([^)]+\)", "", text)
    tags: set[str] = set()
    for code_match in re.finditer(r"`([^`\n]+)`", stripped):
        span = code_match.group(1)
        for token in re.findall(r"\[[^\[\]\n]+\]", span):
            norm = normalize_tag(token)
            if norm is not None:
                tags.add(norm)
    return tags


def script_local_imports(script_path: Path) -> set[str]:
    tree = ast.parse(script_path.read_text(encoding="utf-8"), filename=str(script_path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def build_wiring_snapshot() -> dict[str, object]:
    skills = sorted(p.parent.name for p in (REPO_ROOT / "skills").glob("*/SKILL.md"))
    skill_set = set(skills)
    ref_files = sorted(rel_posix(p) for p in (REPO_ROOT / "references").rglob("*.md"))
    script_files = sorted(rel_posix(p) for p in (REPO_ROOT / "scripts").glob("*.py"))
    asset_files = sorted(rel_posix(p) for p in (REPO_ROOT / "assets").glob("*.md"))

    ref_by_name = {Path(r).name: r for r in ref_files}
    script_by_name = {Path(s).name: s for s in script_files}

    doc_texts = {rel_posix(p): p.read_text(encoding="utf-8") for p in iter_doc_files()}
    skill_edges: dict[str, dict[str, list[str]]] = {}

    for skill in skills:
        rel = f"skills/{skill}/SKILL.md"
        txt = doc_texts[rel]
        next_skills = sorted(
            s for s in set(re.findall(r"\bkratos-[a-z]+\b", txt)) if s != skill and s in skill_set
        )
        cards = sorted(
            ref_by_name[name]
            for name in ref_by_name
            if re.search(rf"(?<![\w\-]){re.escape(name)}(?![\w\-])", txt)
        )
        scripts = sorted(
            script_by_name[name]
            for name in script_by_name
            if re.search(rf"(?<![\w\-]){re.escape(name)}(?![\w\-])", txt)
        )
        skill_edges[skill] = {"skills": next_skills, "refs": cards, "scripts": scripts}

    return {
        "skills": skills,
        "refs": ref_files,
        "scripts": script_files,
        "assets": asset_files,
        "doc_texts": doc_texts,
        "skill_edges": skill_edges,
    }


def find_skill_cycles(edges: dict[str, list[str]]) -> list[frozenset[str]]:
    """Find elementary directed cycles (as node sets) in the skill transition graph."""
    cycles: set[frozenset[str]] = set()
    nodes = sorted(edges)

    def dfs(start: str, cur: str, path: list[str]) -> None:
        for nxt in edges.get(cur, ()):
            if nxt == start and len(path) >= 2:
                cycles.add(frozenset(path))
            elif nxt > start and nxt not in path:
                dfs(start, nxt, [*path, nxt])

    for n in nodes:
        dfs(n, n, [n])
    return sorted(cycles, key=lambda c: (len(c), sorted(c)))


class KratosPluginHygieneTests(unittest.TestCase):
    def test_plugin_manifest_is_valid_json(self) -> None:
        data = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(data.get("name"), "kratos")

    def test_all_skills_have_valid_frontmatter(self) -> None:
        skill_files = sorted((REPO_ROOT / "skills").glob("*/SKILL.md"))
        self.assertGreaterEqual(len(skill_files), 1)
        for skill_md in skill_files:
            fm = parse_frontmatter(skill_md.read_text(encoding="utf-8"))
            self.assertEqual(fm.get("name"), skill_md.parent.name, str(skill_md))
            self.assertTrue(fm.get("description"), f"missing description in {skill_md}")

    def test_dev_agents_md_stays_at_plugin_root_not_leaked_in_rules(self) -> None:
        root_agents = REPO_ROOT / "AGENTS.md"
        self.assertTrue(root_agents.exists())
        text = root_agents.read_text(encoding="utf-8")
        self.assertIn("/agentic-core", text)
        self.assertIn("/skill-taste", text)
        self.assertFalse(
            (REPO_ROOT / "rules" / "AGENTS.md").exists(),
            "plugin dev AGENTS.md must stay at repo root so it does not leak into business repos",
        )

    def test_master_adapter_routes_all_skills_and_no_dead_skill_refs(self) -> None:
        snap = build_wiring_snapshot()
        skills: list[str] = snap["skills"]  # type: ignore[assignment]
        doc_texts: dict[str, str] = snap["doc_texts"]  # type: ignore[assignment]

        adapter_text = doc_texts["rules/kratos_adapter.md"]
        routed = set(re.findall(r"\bkratos-[a-z]+\b", adapter_text))
        self.assertEqual(
            routed,
            set(skills),
            f"kratos_adapter.md routing mismatch: missing={set(skills) - routed}, extra={routed - set(skills)}",
        )

        # Every kratos-* mention across all plugin docs must match an existing skill.
        for rel, txt in doc_texts.items():
            for mentioned in re.findall(r"\bkratos-[a-z]+\b", txt):
                self.assertIn(
                    mentioned,
                    skills,
                    f"{rel} references unknown skill `{mentioned}`",
                )

    def test_plugin_paths_refs_scripts_and_assets_have_zero_broken_links_or_orphans(self) -> None:
        snap = build_wiring_snapshot()
        doc_texts: dict[str, str] = snap["doc_texts"]  # type: ignore[assignment]
        ref_files: list[str] = snap["refs"]  # type: ignore[assignment]
        script_files: list[str] = snap["scripts"]  # type: ignore[assignment]
        asset_files: list[str] = snap["assets"]  # type: ignore[assignment]

        # 1. Explicit <plugin_dir>/... paths must resolve to real files/dirs.
        for rel, txt in doc_texts.items():
            for subpath in re.findall(r"<plugin_dir>/([A-Za-z0-9_./\-]+)", txt):
                cleaned = subpath.rstrip("/.,;)")
                target = REPO_ROOT / cleaned
                self.assertTrue(
                    target.exists(),
                    f"{rel} points to missing plugin path `<plugin_dir>/{cleaned}`",
                )

        # 2. Every reference doc must be referenced by at least one other plugin doc.
        for ref in ref_files:
            name = Path(ref).name
            callers = [
                rel
                for rel, txt in doc_texts.items()
                if rel != ref and re.search(rf"(?<![\w\-]){re.escape(name)}(?![\w\-])", txt)
            ]
            self.assertTrue(callers, f"orphan reference doc never wired from any skill/rule: {ref}")

        # 3. Every script in scripts/ must be doc-referenced or imported by a reachable script.
        direct_scripts = {
            s
            for s in script_files
            if any(
                re.search(rf"(?<![\w\-]){re.escape(Path(s).name)}(?![\w\-])", txt)
                for txt in doc_texts.values()
            )
        }
        reachable_scripts = set(direct_scripts)
        queue = list(direct_scripts)
        by_stem = {Path(s).stem: s for s in script_files}
        while queue:
            cur = queue.pop()
            for mod in script_local_imports(REPO_ROOT / cur):
                target = by_stem.get(mod)
                if target and target not in reachable_scripts:
                    reachable_scripts.add(target)
                    queue.append(target)
        orphan_scripts = sorted(set(script_files) - reachable_scripts)
        self.assertEqual(orphan_scripts, [], f"orphan scripts not wired by docs or imports: {orphan_scripts}")

        # 4. Every asset template must be wired by kratos-setup, PROTOCOL.md, or assets/AGENTS.md.
        asset_hub_text = "\n".join(
            doc_texts[k]
            for k in ("skills/kratos-setup/SKILL.md", "assets/PROTOCOL.md", "assets/AGENTS.md")
        )
        for asset in asset_files:
            name = Path(asset).name
            aliases = ASSET_ALIASES.get(name, (name,))
            self.assertTrue(
                any(alias in asset_hub_text for alias in aliases),
                f"orphan asset template never referenced by setup/PROTOCOL/AGENTS: {asset}",
            )

    def test_skill_graph_has_no_unexpected_cycles(self) -> None:
        snap = build_wiring_snapshot()
        skill_edges: dict[str, dict[str, list[str]]] = snap["skill_edges"]  # type: ignore[assignment]
        adj = {s: info["skills"] for s, info in skill_edges.items()}
        cycles = find_skill_cycles(adj)
        unexpected = [sorted(c) for c in cycles if c not in ALLOWED_SKILL_CYCLES]
        self.assertEqual(
            unexpected,
            [],
            f"unexpected skill transition cycles detected (verify intent or break loop): {unexpected}",
        )

    def test_protocol_tags_are_normalized_registered_and_wired_producer_to_consumer(self) -> None:
        snap = build_wiring_snapshot()
        doc_texts: dict[str, str] = snap["doc_texts"]  # type: ignore[assignment]

        # 1. Zero unregistered/drifted tags, and every doc using a tag is wired in TAG_REGISTRY.
        unregistered: list[str] = []
        unwired_uses: list[str] = []
        for rel, txt in doc_texts.items():
            for tag in sorted(extract_tags(txt)):
                if tag not in TAG_REGISTRY:
                    unregistered.append(f"{rel}: {tag}")
                else:
                    known_files = set(TAG_REGISTRY[tag]["producers"]) | set(
                        TAG_REGISTRY[tag]["consumers"]
                    )
                    if rel not in known_files:
                        unwired_uses.append(f"{rel}: {tag}")
        self.assertEqual(
            unregistered,
            [],
            "unregistered or drifted protocol tags found (register in TAG_REGISTRY or normalize): "
            + ", ".join(unregistered),
        )
        self.assertEqual(
            unwired_uses,
            [],
            "protocol tag used in file not declared in TAG_REGISTRY producers/consumers: "
            + ", ".join(unwired_uses),
        )

        # 2. Every registered tag has live producers and consumers that actually contain the tag.
        for tag, wiring in TAG_REGISTRY.items():
            producers = wiring["producers"]
            consumers = wiring["consumers"]
            self.assertTrue(producers, f"tag {tag} has no declared producers")
            self.assertTrue(consumers, f"tag {tag} has no declared consumers")

            for role, paths in (("producer", producers), ("consumer", consumers)):
                for rel in paths:
                    full = REPO_ROOT / rel
                    self.assertTrue(full.exists(), f"tag {tag} {role} file missing: {rel}")
                    if rel.endswith(".md"):
                        present = tag in extract_tags(doc_texts[rel])
                    else:
                        # Python script check (e.g., drift_radar.py emitting [Stale?] or protocol_gates.py parsing TBD)
                        raw = full.read_text(encoding="utf-8")
                        needle = "TBD" if tag == "[TBD: bootstrap]" else tag
                        present = needle in raw
                    self.assertTrue(
                        present,
                        f"broken tag wiring: {tag} declared {role} `{rel}` does not contain it",
                    )


def print_wiring_graph() -> None:
    snap = build_wiring_snapshot()
    skill_edges: dict[str, dict[str, list[str]]] = snap["skill_edges"]  # type: ignore[assignment]
    print("=== Kratos Plugin Wiring Topology ===")
    print("\n[Skills -> Next Skills | Specialist Cards / Refs | Scripts]")
    for skill, info in skill_edges.items():
        nxt = ", ".join(info["skills"]) or "-"
        refs = ", ".join(Path(r).name for r in info["refs"]) or "-"
        scripts = ", ".join(Path(s).name for s in info["scripts"]) or "-"
        print(f"  {skill:18s} | next: {nxt:28s} | refs: {refs} | scripts: {scripts}")

    adj = {s: info["skills"] for s, info in skill_edges.items()}
    cycles = [sorted(c) for c in find_skill_cycles(adj)]
    print(f"\n[Skill Cycles] {cycles} (all expected: {all(frozenset(c) in ALLOWED_SKILL_CYCLES for c in cycles)})")

    print("\n[Protocol Tags: Producers -> Consumers]")
    for tag, wiring in TAG_REGISTRY.items():
        prods = ", ".join(Path(p).name if not p.endswith("SKILL.md") else Path(p).parent.name for p in wiring["producers"])
        cons = ", ".join(Path(p).name if not p.endswith("SKILL.md") else Path(p).parent.name for p in wiring["consumers"])
        print(f"  {tag:36s} | {prods}  -->  {cons}")


if __name__ == "__main__":
    if "--graph" in sys.argv:
        sys.argv.remove("--graph")
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(KratosPluginHygieneTests)
        result = unittest.TextTestRunner(verbosity=0).run(suite)
        print_wiring_graph()
        sys.exit(0 if result.wasSuccessful() else 1)
    unittest.main()
