"""Governance path blacklist, strict allowlist globs, manifest parsing, and shard squash auditing."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re

from locked_tests import _parse_nul_pairs

from .git_core import HEX_SHA_RE, norm_repo_path, run_git, split_lf_lines
from .plan_locks import parse_plan_red_locks

ROOT_GOVERNANCE_FILES: frozenset[str] = frozenset(
    {
        "agents.md",
        "agents.local.md",
        "gemini.md",
        "protocol.md",
        "tracks.md",
        "backlog.md",
        "spec.md",
        "plan.md",
        ".gitattributes",
        ".gitmodules",
    }
)
ANY_DEPTH_GOVERNANCE_NAMES: frozenset[str] = frozenset(
    {"agents.md", "agents.local.md", "gemini.md", ".gitattributes"}
)
GOVERNANCE_PREFIXES: tuple[str, ...] = (
    "kratos/",
    ".agents/",
    ".agent/",
    "_agents/",
    "_agent/",
    ".githooks/",
    ".work/",
)


def is_governance_path(rel: str, extra_protected: set[str] | None = None) -> bool:
    norm = norm_repo_path(rel)
    low = norm.lower()
    basename = low.rsplit("/", 1)[-1]
    if (
        low in ROOT_GOVERNANCE_FILES
        or basename in ANY_DEPTH_GOVERNANCE_NAMES
        or low.startswith(GOVERNANCE_PREFIXES)
    ):
        return True
    if extra_protected and low in {norm_repo_path(p).lower() for p in extra_protected}:
        return True
    return False


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Compile path-anchored glob where `*`/`?` and intra-segment `**` never cross `/`; only whole-segment `**` crosses dirs."""
    out: list[str] = ["^"]
    i = 0
    n = len(pattern)
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                at_seg_start = i == 0 or pattern[i - 1] == "/"
                if at_seg_start and i + 2 < n and pattern[i + 2] == "/":
                    out.append("(?:[^/]+/)*")
                    i += 3
                    continue
                if at_seg_start and i + 2 == n:
                    out.append(".*")
                    i += 2
                    continue
                out.append("[^/]*")
                i += 2
                continue
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            j = i + 1
            if j < n and pattern[j] in ("!", "^"):
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(c))
                i += 1
            else:
                body = pattern[i + 1 : j]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append(f"(?!/)([{body}])")
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def matches_strict_allowlist(rel: str, allow_globs: list[str]) -> bool:
    """Path-anchored glob match: bare filenames stay at root, `*` never crosses `/` (use `**`)."""
    norm = norm_repo_path(rel)
    norm_cmp = norm.lower() if os.name == "nt" else norm
    for g in allow_globs:
        ng = norm_repo_path(g)
        ng_cmp = ng.lower() if os.name == "nt" else ng
        if _glob_to_regex(ng_cmp).match(norm_cmp):
            return True
    return False


def _parse_manifest_cmd_list(raw: object, field_name: str) -> list[str | list[str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise RuntimeError(
            f"manifest `{field_name}` must be a list of command strings or argv string arrays."
        )
    out: list[str | list[str]] = []
    for idx, item in enumerate(raw):
        if isinstance(item, str):
            if not item.strip():
                raise RuntimeError(f"manifest `{field_name}[{idx}]` must be a non-empty command string.")
            out.append(item)
        elif isinstance(item, list):
            if not item or not all(isinstance(x, str) for x in item) or not item[0].strip():
                raise RuntimeError(
                    f"manifest `{field_name}[{idx}]` argv array must be a non-empty list of strings."
                )
            out.append(list(item))
        else:
            raise RuntimeError(
                f"manifest `{field_name}[{idx}]` must be a command string or argv string array."
            )
    return out


def _parse_manifest_env(raw: object) -> dict[str, str | None]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RuntimeError("manifest `env` must be an object mapping variable names to strings or null.")
    out: dict[str, str | None] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip():
            raise RuntimeError("manifest `env` keys must be non-empty strings.")
        if v is not None and not isinstance(v, str):
            raise RuntimeError(f"manifest `env[{k!r}]` must be a string or null (to unset).")
        out[k] = v
    return out


def load_manifest(manifest_path: Path) -> tuple[list[dict], dict]:
    if not manifest_path.is_file():
        raise RuntimeError(
            f"manifest file not found: {manifest_path}. Next: pass --manifest <path/to/manifest.json>."
        )
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"invalid manifest JSON '{manifest_path}': {exc}") from exc

    shards = data.get("shards") if isinstance(data, dict) else None
    if not isinstance(shards, list) or not shards:
        raise RuntimeError(
            "manifest must contain non-empty `shards` list: "
            '{"shards": [{"worker": "...", "commit": "<hex-sha>", "allow": ["path/or/glob"]}]}'
        )
    parsed: list[dict] = []
    seen_workers: set[str] = set()
    for idx, entry in enumerate(shards):
        if not isinstance(entry, dict):
            raise RuntimeError(f"manifest shard #{idx} must be an object.")
        worker = str(entry.get("worker", "")).strip()
        commit = str(entry.get("commit", "")).strip()
        allow = entry.get("allow")
        if not worker:
            raise RuntimeError(f"manifest shard #{idx} missing non-empty `worker`.")
        if worker in seen_workers:
            raise RuntimeError(f"duplicate worker `{worker}` in manifest.")
        seen_workers.add(worker)
        if not HEX_SHA_RE.match(commit):
            raise RuntimeError(
                f"manifest shard `{worker}` commit `{commit}` must be an immutable 7–40 hex SHA "
                "(mutable branch names are forbidden to prevent TOCTOU)."
            )
        if not isinstance(allow, list) or not allow or not all(isinstance(a, str) and a.strip() for a in allow):
            raise RuntimeError(
                f"manifest shard `{worker}` must provide a non-empty string list `allow`."
            )
        parsed.append({"worker": worker, "commit": commit, "allow": [a.strip() for a in allow]})

    raw_collect_all = data.get("collect_all_lint")
    if raw_collect_all is not None and not isinstance(raw_collect_all, bool):
        raise RuntimeError("manifest `collect_all_lint` must be a boolean (`true` or `false`).")

    cfg = {
        "lint_cmds": _parse_manifest_cmd_list(data.get("lint_cmds"), "lint_cmds"),
        "test_cmds": _parse_manifest_cmd_list(data.get("test_cmds"), "test_cmds"),
        "env": _parse_manifest_env(data.get("env")),
        "collect_all_lint": raw_collect_all,
    }
    return parsed, cfg


def load_plan_lock_refs(repo: Path, plan_paths: list[str]) -> tuple[list[str], set[str], list[dict]]:
    refs: list[str] = []
    protected: set[str] = set()
    malformed_violations: list[dict] = []
    repo_res = repo.resolve()
    for raw_p in plan_paths:
        p = Path(raw_p)
        abs_p = p.resolve() if p.is_absolute() else (repo_res / p).resolve()
        if not abs_p.is_file():
            raise RuntimeError(
                f"plan file not found for --locks-from-plan '{raw_p}'. Next: pass a valid plan.md path."
            )
        rel_label = abs_p.relative_to(repo_res).as_posix() if abs_p.is_relative_to(repo_res) else raw_p
        if abs_p.is_relative_to(repo_res):
            protected.add(rel_label)
        shas, malformed = parse_plan_red_locks(abs_p.read_text(encoding="utf-8", errors="replace"))
        if malformed:
            malformed_violations.append(
                {
                    "worker": "(plan)",
                    "code": "MALFORMED_LOCK_ANCHOR",
                    "file": rel_label,
                    "detail": (
                        f"`{rel_label}` contains malformed red-lock anchor(s): {malformed}. "
                        "Omit `[red_lock: ...]` until RED_WAVE commits `<red_sha>`, "
                        "or fix to `[red_lock: <7..40-hex-sha>]`."
                    ),
                }
            )
        for s in shas:
            if s not in refs:
                refs.append(s)
    return refs, protected, malformed_violations


def preflight_shards(
    repo: Path,
    pre_sha: str,
    shards: list[dict],
    locked_files: set[str],
    extra_protected: set[str],
) -> tuple[list[dict], list[dict]]:
    """Verify every shard's three-dot diff before mutating repo; returns (resolved_shards, violations)."""
    resolved: list[dict] = []
    violations: list[dict] = []
    owner_by_path: dict[str, str] = {}

    for shard in shards:
        worker = shard["worker"]
        commit = shard["commit"]
        allow = shard["allow"]

        rev = run_git(repo, ["rev-parse", "--verify", f"{commit}^{{commit}}"])
        if rev.returncode != 0:
            raise RuntimeError(
                f"shard `{worker}` commit `{commit}` not found in repository. "
                "Next: fetch/verify commit SHA before running merge-wave."
            )
        full_sha = rev.stdout.strip()

        diff_proc = run_git(
            repo,
            ["diff", "--no-renames", "--raw", "-z", f"{pre_sha}...{full_sha}"],
        )
        if diff_proc.returncode != 0:
            raise RuntimeError(
                f"git diff {pre_sha[:12]}...{full_sha[:12]} failed for `{worker}`: {diff_proc.stderr.strip()}"
            )
        touched_entries: list[tuple[str, str, str]] = []
        for meta, raw_path in _parse_nul_pairs(diff_proc.stdout):
            rel = norm_repo_path(raw_path)
            if not rel:
                continue
            parts = meta.split()
            new_mode = parts[1] if len(parts) >= 2 else ""
            status = parts[-1][:1] if parts else "M"
            touched_entries.append((rel, new_mode, status))

        if not touched_entries:
            violations.append(
                {"worker": worker, "code": "EMPTY_SHARD", "detail": f"`{worker}` ({full_sha[:7]}) changed 0 files"}
            )
            continue

        locked_cmp = {p.lower() for p in locked_files} if os.name == "nt" else locked_files
        touched: list[str] = []
        for rel, new_mode, status in touched_entries:
            touched.append(rel)
            rel_key = rel.lower() if os.name == "nt" else rel
            if status != "D" and new_mode == "120000":
                violations.append(
                    {
                        "worker": worker,
                        "code": "SYMLINK_FORBIDDEN",
                        "file": rel,
                        "detail": f"`{worker}` added/modified git symlink `{rel}` (mode 120000 forbidden in wave shards)",
                    }
                )
            elif status != "D" and new_mode == "160000":
                violations.append(
                    {
                        "worker": worker,
                        "code": "SUBMODULE_FORBIDDEN",
                        "file": rel,
                        "detail": f"`{worker}` added/modified gitlink submodule `{rel}` (mode 160000 forbidden in wave shards)",
                    }
                )
            elif is_governance_path(rel, extra_protected):
                violations.append(
                    {
                        "worker": worker,
                        "code": "GOVERNANCE_FILE_TOUCHED",
                        "file": rel,
                        "detail": f"`{worker}` touched governance file `{rel}`",
                    }
                )
            elif rel_key in locked_cmp:
                violations.append(
                    {
                        "worker": worker,
                        "code": "LOCKED_TEST_TOUCHED",
                        "file": rel,
                        "detail": f"`{worker}` touched locked test `{rel}`",
                    }
                )
            elif not matches_strict_allowlist(rel, allow):
                violations.append(
                    {
                        "worker": worker,
                        "code": "OUT_OF_ALLOWLIST",
                        "file": rel,
                        "detail": f"`{worker}` touched `{rel}` outside allowlist {allow}",
                    }
                )
            elif rel_key in owner_by_path:
                violations.append(
                    {
                        "worker": worker,
                        "code": "SHARD_PATH_OVERLAP",
                        "file": rel,
                        "detail": f"`{rel}` modified by both `{owner_by_path[rel_key]}` and `{worker}` (move shared registration to SKELETON_WAVE)",
                    }
                )
            else:
                owner_by_path[rel_key] = worker

        resolved.append({"worker": worker, "commit": full_sha, "allow": allow, "files": touched})

    return resolved, violations


def apply_shards_squash(work_repo: Path, resolved_shards: list[dict]) -> tuple[bool, dict | None]:
    """Sequentially squash-merge shards in `work_repo` (no rename-following); returns (ok, conflict_info)."""
    for shard in resolved_shards:
        worker = shard["worker"]
        sha = shard["commit"]
        m_proc = run_git(work_repo, ["merge", "--squash", "-X", "no-renames", sha])
        if m_proc.returncode != 0:
            unmerged = run_git(work_repo, ["diff", "--name-only", "--diff-filter=U"])
            cfiles = [ln.strip() for ln in split_lf_lines(unmerged.stdout) if ln.strip()]
            return False, {
                "worker": worker,
                "commit": sha[:12],
                "conflict_files": cfiles,
                "stderr": (m_proc.stderr or m_proc.stdout).strip()[:300],
            }
        st = run_git(work_repo, ["diff", "--cached", "--quiet"])
        if st.returncode != 0:
            c_proc = run_git(work_repo, ["commit", "--no-verify", "--no-gpg-sign", "-m", f"wip: {worker}"])
            if c_proc.returncode != 0:
                raise RuntimeError(
                    f"failed to create temporary wip commit for `{worker}` ({sha[:12]}): "
                    f"{(c_proc.stderr or c_proc.stdout).strip()[:300]}"
                )
    return True, None


def post_merge_path_audit(
    work_repo: Path,
    pre_sha: str,
    resolved_shards: list[dict],
    locked_files: set[str],
    extra_protected: set[str],
) -> tuple[list[dict], set[str]]:
    """Re-verify actual `pre_sha..HEAD` changed paths & modes after squash merges (defeats rename/symlink)."""
    diff_proc = run_git(work_repo, ["diff", "--no-renames", "--raw", "-z", f"{pre_sha}..HEAD"])
    if diff_proc.returncode != 0:
        return [{"worker": "(post-merge)", "code": "POST_MERGE_DIFF_ERROR", "detail": diff_proc.stderr.strip()}], set()
    all_allows = [pat for s in resolved_shards for pat in s["allow"]]
    locked_cmp = {p.lower() for p in locked_files} if os.name == "nt" else locked_files
    violations: list[dict] = []
    changed_paths: set[str] = set()
    for meta, raw in _parse_nul_pairs(diff_proc.stdout):
        rel = norm_repo_path(raw)
        if not rel:
            continue
        parts = meta.split()
        new_mode = parts[1] if len(parts) >= 2 else ""
        status = parts[-1][:1] if parts else "M"
        rel_key = rel.lower() if os.name == "nt" else rel
        changed_paths.add(rel_key)
        if status != "D" and new_mode == "120000":
            violations.append(
                {
                    "worker": "(post-merge)",
                    "code": "SYMLINK_FORBIDDEN",
                    "file": rel,
                    "detail": f"post-merge diff added/modified git symlink `{rel}` (mode 120000 forbidden)",
                }
            )
        elif status != "D" and new_mode == "160000":
            violations.append(
                {
                    "worker": "(post-merge)",
                    "code": "SUBMODULE_FORBIDDEN",
                    "file": rel,
                    "detail": f"post-merge diff added/modified gitlink submodule `{rel}` (mode 160000 forbidden)",
                }
            )
        elif is_governance_path(rel, extra_protected):
            violations.append(
                {
                    "worker": "(post-merge)",
                    "code": "GOVERNANCE_FILE_TOUCHED",
                    "file": rel,
                    "detail": f"post-merge diff touched governance file `{rel}`",
                }
            )
        elif rel_key in locked_cmp:
            violations.append(
                {
                    "worker": "(post-merge)",
                    "code": "LOCKED_TEST_TOUCHED",
                    "file": rel,
                    "detail": f"post-merge diff touched locked test `{rel}`",
                }
            )
        elif not matches_strict_allowlist(rel, all_allows):
            violations.append(
                {
                    "worker": "(post-merge)",
                    "code": "OUT_OF_ALLOWLIST",
                    "file": rel,
                    "detail": f"post-merge diff touched `{rel}` outside combined allowlist",
                }
            )
    return violations, changed_paths
