"""Shared read-only wave context preparation and green-wave `verify_scope` audit helper."""

from __future__ import annotations

import os
from pathlib import Path

from locked_tests import collect_locked_files
from verify_scope import analyze as analyze_scope

from .git_core import norm_repo_path, run_git
from .git_state import check_blocked_inflight, get_dirty_paths
from .manifest import load_manifest, load_plan_lock_refs, preflight_shards
from .proc import preflight_command_specs


def prepare_wave_context(
    repo: Path,
    *,
    action: str,
    wave: str,
    manifest_path: Path,
    lint_cmds: list[str],
    test_cmds: list[str],
    locked_from: list[str],
    locks_from_plan: list[str],
    confirm_token: str = "",
) -> tuple[dict | None, tuple[int, dict] | None]:
    """Run shared read-only validation before touching worktree or HEAD."""
    if wave not in {"skeleton", "red", "green"}:
        raise RuntimeError(f"invalid --wave '{wave}'. Next: use skeleton, red, or green.")

    shards, manifest_cfg = load_manifest(manifest_path)
    if lint_cmds and manifest_cfg["lint_cmds"]:
        raise RuntimeError(
            "cannot combine CLI --lint-cmd with manifest `lint_cmds`. "
            "Next: put lint commands in one place only (manifest `lint_cmds` preferred on Windows)."
        )
    if test_cmds and manifest_cfg["test_cmds"]:
        raise RuntimeError(
            "cannot combine CLI --test-cmd with manifest `test_cmds`. "
            "Next: put test commands in one place only (manifest `test_cmds` preferred on Windows)."
        )
    eff_lint_cmds: list[str | list[str]] = manifest_cfg["lint_cmds"] or list(lint_cmds)
    eff_test_cmds: list[str | list[str]] = manifest_cfg["test_cmds"] or list(test_cmds)
    eff_env: dict[str, str | None] = manifest_cfg["env"]

    if action == "merge-wave" and wave == "red" and not confirm_token and not eff_test_cmds:
        raise RuntimeError(
            "red wave Run 1 requires at least one --test-cmd (or manifest `test_cmds`) to verify failing assertions. "
            "Next: pass --test-cmd <cmd> or add `test_cmds` to manifest.json."
        )

    preflight_command_specs(repo, [*eff_lint_cmds, *eff_test_cmds], eff_env)

    blocked = check_blocked_inflight(repo, action, wave)
    if blocked is not None:
        return None, (2, blocked)

    dirty = get_dirty_paths(repo, ignore_work_dir=True)
    if dirty:
        return None, (
            2,
            {
                "action": action,
                "wave": wave,
                "status": "BLOCKED",
                "reason": f"worktree is dirty ({len(dirty)} uncommitted item(s), e.g. {dirty[0]})",
            },
        )

    head_proc = run_git(repo, ["rev-parse", "--verify", "HEAD^{commit}"])
    if head_proc.returncode != 0:
        raise RuntimeError("HEAD is unborn. Next: create an initial commit first.")
    pre_sha = head_proc.stdout.strip()

    plan_lock_refs, extra_protected, plan_malformed = load_plan_lock_refs(repo, locks_from_plan)
    if plan_malformed:
        return None, (
            2,
            {
                "action": action,
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "violations": plan_malformed,
            },
        )
    all_lock_refs = list(dict.fromkeys([*locked_from, *plan_lock_refs]))
    locked_files = collect_locked_files(repo, all_lock_refs, run_git) if all_lock_refs else set()

    resolved_shards, violations = preflight_shards(
        repo, pre_sha, shards, locked_files, extra_protected
    )
    if violations:
        return None, (
            2,
            {
                "action": action,
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "violations": violations,
            },
        )

    return (
        {
            "manifest_cfg": manifest_cfg,
            "eff_lint_cmds": eff_lint_cmds,
            "eff_test_cmds": eff_test_cmds,
            "eff_env": eff_env,
            "pre_sha": pre_sha,
            "all_lock_refs": all_lock_refs,
            "locked_files": locked_files,
            "extra_protected": extra_protected,
            "resolved_shards": resolved_shards,
        },
        None,
    )


def audit_green_wave_scope(
    repo: Path,
    *,
    pre_sha: str,
    wave_changed: set[str],
    locked_from: list[str],
    locks_from_plan: list[str],
    inflight_marker_name: str,
) -> tuple[list[dict], list[dict]]:
    """Run `verify_scope` on staged green wave, separating pre-wave `[TEST_DISPUTE]` notices from blockers."""
    cur_head = run_git(repo, ["rev-parse", "HEAD"]).stdout.strip()
    scope_rep = analyze_scope(
        repo=repo,
        base_sha=pre_sha,
        head_sha=cur_head,
        worktree=False,
        test_globs=[],
        ignore_globs=[],
        interactive_matchers=[],
        guard_matchers=[],
        assert_matchers=[],
        locked_from_refs=locked_from,
        max_lines=0,
        no_hints=True,
        no_fail=False,
        locks_from_plan=locks_from_plan,
        ignore_inflight_markers={inflight_marker_name},
        ignore_work_untracked=True,
    )
    blocking_flags: list[dict] = []
    pre_wave_locked_notices: list[dict] = []
    for rf in scope_rep["red_flags"]:
        rf_file = norm_repo_path(str(rf.get("file", "")))
        rf_key = rf_file.lower() if os.name == "nt" else rf_file
        rf_lock = str(rf.get("locked_from", "")).strip()
        if rf.get("type") == "LOCKED_TEST_MODIFIED" and rf_file and rf_key not in wave_changed and rf_lock:
            pre_diff = run_git(
                repo,
                ["diff", "--raw", "--no-renames", rf_lock, pre_sha, "--", rf_file],
            )
            if pre_diff.returncode == 0 and pre_diff.stdout.strip():
                pre_wave_locked_notices.append(rf)
                continue
        blocking_flags.append(rf)
    return blocking_flags, pre_wave_locked_notices
