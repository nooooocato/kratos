"""Non-committing detached-HEAD `preflight` wave execution on warm inherit cache."""

from __future__ import annotations

import os
from pathlib import Path

from .git_core import run_git
from .git_state import (
    acquire_inflight_marker,
    branch_drift_payload,
    check_branch_drift,
    check_post_cmd_integrity,
    current_branch_name,
    current_branch_ref,
    get_dirty_paths,
    preflight_inflight_path,
    rollback_wave,
)
from .manifest import apply_shards_squash, post_merge_path_audit
from .proc import run_cmd_sequence, write_log
from .wave_common import audit_green_wave_scope, prepare_wave_context


def preflight_wave(
    repo: Path,
    *,
    wave: str,
    manifest_path: Path,
    lint_cmds: list[str],
    test_cmds: list[str],
    locked_from: list[str],
    locks_from_plan: list[str],
    timeout_sec: int,
    collect_all_lint: bool = False,
) -> tuple[int, dict]:
    """Non-committing detached-HEAD preflight for 1..K arrived shards on warm inherit cache."""
    ctx, early = prepare_wave_context(
        repo,
        action="preflight",
        wave=wave,
        manifest_path=manifest_path,
        lint_cmds=lint_cmds,
        test_cmds=test_cmds,
        locked_from=locked_from,
        locks_from_plan=locks_from_plan,
    )
    if early is not None:
        return early
    assert ctx is not None

    manifest_cfg = ctx["manifest_cfg"]
    eff_lint_cmds = ctx["eff_lint_cmds"]
    eff_test_cmds = ctx["eff_test_cmds"]
    eff_env = ctx["eff_env"]
    eff_collect_all = (
        True
        if collect_all_lint
        else (True if manifest_cfg["collect_all_lint"] is None else bool(manifest_cfg["collect_all_lint"]))
    )
    pre_sha = ctx["pre_sha"]
    all_lock_refs = ctx["all_lock_refs"]
    locked_files = ctx["locked_files"]
    extra_protected = ctx["extra_protected"]
    resolved_shards = ctx["resolved_shards"]

    orig_branch = current_branch_name(repo)
    orig_branch_ref = current_branch_ref(repo)
    inflight_p = preflight_inflight_path(repo)
    if not acquire_inflight_marker(
        inflight_p,
        {
            "action": "preflight",
            "wave": wave,
            "pre_wave": pre_sha,
            "orig_branch": orig_branch,
            "orig_branch_ref": orig_branch_ref,
            "pid": os.getpid(),
        },
    ):
        return 2, {
            "action": "preflight",
            "wave": wave,
            "status": "BLOCKED",
            "reason": (
                f"concurrent or interrupted preflight already holds `{inflight_p.relative_to(repo).as_posix()}`; "
                "wait for completion or run `rollback-wave`"
            ),
        }
    try:
        det = run_git(repo, ["checkout", "--detach", pre_sha])
        if det.returncode != 0:
            raise RuntimeError(f"failed to detach HEAD for preflight trial: {det.stderr.strip()}")

        ok_merge, conflict = apply_shards_squash(repo, resolved_shards)
        if not ok_merge:
            return 2, {
                "action": "preflight",
                "wave": wave,
                "status": "CONFLICT",
                "pre_wave": pre_sha[:12],
                "conflict": conflict,
            }

        post_v, wave_changed = post_merge_path_audit(
            repo, pre_sha, resolved_shards, locked_files, extra_protected
        )
        if post_v:
            return 2, {
                "action": "preflight",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "violations": post_v,
            }
        if not wave_changed:
            return 2, {
                "action": "preflight",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "reason": f"preflight produced zero net diff against {pre_sha[:12]} (EMPTY_WAVE)",
            }

        pre_wave_locked_notices: list[dict] = []
        if wave == "green" and (all_lock_refs or locks_from_plan):
            blocking_flags, pre_wave_locked_notices = audit_green_wave_scope(
                repo,
                pre_sha=pre_sha,
                wave_changed=wave_changed,
                locked_from=locked_from,
                locks_from_plan=locks_from_plan,
                inflight_marker_name="preflight-inflight.json",
            )
            if blocking_flags:
                return 2, {
                    "action": "preflight",
                    "wave": wave,
                    "status": "BOUNCE",
                    "pre_wave": pre_sha[:12],
                    "reason": "verify_scope flagged locked-test or protocol-gate violation during preflight",
                    "red_flags": blocking_flags,
                }

        pre_cmd_head = run_git(repo, ["rev-parse", "HEAD"]).stdout.strip()
        pre_cmd_tree = run_git(repo, ["rev-parse", "HEAD^{tree}"]).stdout.strip()
        shard_workers = [s["worker"] for s in resolved_shards]

        lint_ok, lint_checks, lint_log = run_cmd_sequence(
            repo,
            eff_lint_cmds,
            timeout_sec,
            expect_nonzero=False,
            env_overrides=eff_env,
            continue_on_fail=eff_collect_all,
        )
        if not lint_ok:
            log_path = write_log(repo, f"preflight-{wave}-lint", lint_log)
            drifted_sha = check_branch_drift(repo, orig_branch_ref, pre_sha)
            if drifted_sha:
                return branch_drift_payload(
                    action="preflight",
                    wave=wave,
                    pre_sha=pre_sha,
                    orig_branch=orig_branch,
                    orig_branch_ref=orig_branch_ref,
                    drifted_sha=drifted_sha,
                    checks=lint_checks,
                    log_path=log_path,
                    shards=shard_workers,
                )
            reason = (
                f"preflight {wave} lint gate failed (skipped {len(eff_test_cmds)} test command(s); HEAD unchanged at {pre_sha[:12]})"
                if eff_test_cmds
                else f"preflight {wave} lint gate failed (HEAD unchanged at {pre_sha[:12]})"
            )
            return 2, {
                "action": "preflight",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "head_unchanged": pre_sha[:12],
                "shards": shard_workers,
                "reason": reason,
                "checks": lint_checks,
                "log_path": str(log_path),
            }

        test_ok = True
        test_checks: list[dict] = []
        test_log = ""
        if eff_test_cmds:
            test_ok, test_checks, test_log = run_cmd_sequence(
                repo,
                eff_test_cmds,
                timeout_sec,
                expect_nonzero=(wave == "red"),
                env_overrides=eff_env,
                continue_on_fail=eff_collect_all,
            )

        checks = [*lint_checks, *test_checks]
        cmd_log = "\n".join(c for c in (lint_log, test_log) if c)
        log_path = write_log(repo, f"preflight-{wave}", cmd_log) if (eff_lint_cmds or eff_test_cmds) else None

        drifted_sha, integrity_issues = check_post_cmd_integrity(
            repo,
            pre_sha=pre_sha,
            pre_cmd_head=pre_cmd_head,
            pre_cmd_tree=pre_cmd_tree,
            orig_branch_ref=orig_branch_ref,
        )
        if drifted_sha:
            return branch_drift_payload(
                action="preflight",
                wave=wave,
                pre_sha=pre_sha,
                orig_branch=orig_branch,
                orig_branch_ref=orig_branch_ref,
                drifted_sha=drifted_sha,
                checks=checks,
                log_path=log_path,
                shards=shard_workers,
            )

        if not test_ok:
            if wave == "red":
                any_spawn_fail = any(c.get("spawn_failed") for c in test_checks)
                reason = (
                    "preflight red test command failed to spawn (missing executable — NOT a valid red test)"
                    if any_spawn_fail
                    else "preflight red test exited 0 (unexpected green) or timed out"
                )
            else:
                reason = f"preflight {wave} test command failed (HEAD unchanged at {pre_sha[:12]})"
            return 2, {
                "action": "preflight",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "head_unchanged": pre_sha[:12],
                "shards": shard_workers,
                "reason": reason,
                "checks": checks,
                "log_path": str(log_path) if log_path else None,
            }

        if integrity_issues:
            return 2, {
                "action": "preflight",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "head_unchanged": pre_sha[:12],
                "shards": shard_workers,
                "reason": (
                    "preflight gate commands mutated HEAD, git refs, or committed tree "
                    f"({'; '.join(integrity_issues)}; forbidden); rolled back cleanly"
                ),
                "checks": checks,
                "log_path": str(log_path) if log_path else None,
            }
        post_dirty = get_dirty_paths(repo, ignore_work_dir=True, tracked_only=(wave == "red"))
        if post_dirty:
            dirty_kind = "mutated tracked files or index" if wave == "red" else "left dirty worktree"
            return 2, {
                "action": "preflight",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "head_unchanged": pre_sha[:12],
                "shards": shard_workers,
                "reason": (
                    f"preflight gate commands {dirty_kind} ({post_dirty[0]}); "
                    "lint_cmds/test_cmds must be check-only (format in shard before committing); "
                    "rolled back cleanly"
                ),
                "checks": checks,
                "log_path": str(log_path) if log_path else None,
            }

        res: dict = {
            "action": "preflight",
            "wave": wave,
            "status": "PREFLIGHT_PASS",
            "pre_wave": pre_sha[:12],
            "head_unchanged": pre_sha[:12],
            "shards": shard_workers,
            "checks": checks,
            "log_path": str(log_path) if log_path else None,
            "next": (
                "Diagnostic only (HEAD unchanged, no commit created); "
                "run `merge-wave` once all wave shards are ready."
            ),
        }
        if pre_wave_locked_notices:
            res["pre_wave_locked_notices"] = pre_wave_locked_notices
        return 0, res
    finally:
        rollback_wave(
            repo,
            pre_sha,
            orig_branch=orig_branch,
            orig_branch_ref=orig_branch_ref,
            prune_pending_refs=False,
            force_detach_on_mismatch=True,
            preserve_concurrent_branch=True,
            trust_caller_state=True,
        )
