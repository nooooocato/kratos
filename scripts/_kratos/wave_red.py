"""Explicit 2-step token-bound RED_WAVE verification and commit state machine."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re

from .git_core import run_git
from .git_state import (
    acquire_inflight_marker,
    branch_drift_payload,
    check_branch_drift,
    check_post_cmd_integrity,
    current_branch_name,
    current_branch_ref,
    get_dirty_paths,
    prune_pending_red_refs_for_pre_wave,
    red_inflight_path,
    red_pending_ref,
    red_receipt_path,
    rollback_wave,
    snapshot_head_refs,
    stable_hash,
)
from .manifest import apply_shards_squash, post_merge_path_audit
from .proc import run_cmd_sequence, write_log

TOKEN_RE = re.compile(r"^([0-9a-f]{40}):([0-9a-f]{16})$")


def _confirm_red_wave(
    repo: Path,
    *,
    pre_sha: str,
    resolved_shards: list[dict],
    manifest_hash: str,
    locks_hash: str,
    lint_hash: str,
    test_hash: str,
    env_hash: str,
    cmds_hash: str,
    eff_lint_cmds: list[str | list[str]],
    eff_test_cmds: list[str | list[str]],
    eff_env: dict[str, str | None],
    commit_msg: str,
    confirm_token: str,
) -> tuple[int, dict]:
    inflight_p = red_inflight_path(repo)
    tm = TOKEN_RE.match(confirm_token.strip())
    if not tm:
        raise RuntimeError(
            f"invalid --confirm-token '{confirm_token}'. "
            "Next: run red wave without --confirm-token first and pass the emitted CONFIRM_TOKEN."
        )
    expected_tree_oid = tm.group(1)
    receipt_p = red_receipt_path(repo, expected_tree_oid)
    if not receipt_p.is_file():
        return 2, {
            "action": "merge-wave",
            "wave": "red",
            "status": "BOUNCE",
            "pre_wave": pre_sha[:12],
            "reason": (
                f"TOKEN_MISMATCH: missing Run 1 verification receipt for `{expected_tree_oid[:12]}`; "
                "re-run red wave without --confirm-token"
            ),
        }
    try:
        receipt = json.loads(receipt_p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        receipt = {}
    log_file = Path(str(receipt.get("log_path", "")))
    log_valid = (
        log_file.is_file()
        and hashlib.sha256(log_file.read_bytes()).hexdigest()[:16] == tm.group(2)
    )
    tree_chk = run_git(repo, ["cat-file", "-t", expected_tree_oid])
    tree_valid = tree_chk.returncode == 0 and tree_chk.stdout.strip() == "tree"
    cur_branch = current_branch_name(repo)
    cur_branch_ref = current_branch_ref(repo)
    rec_branch_ref = str(receipt.get("orig_branch_ref", "")).strip()
    if rec_branch_ref:
        branch_ok = rec_branch_ref == cur_branch_ref
    else:
        branch_ok = not receipt.get("orig_branch") or receipt.get("orig_branch") == cur_branch
    expected_pending_ref = red_pending_ref(expected_tree_oid)
    rec_pending_ref = str(receipt.get("pending_ref", "")).strip()
    pending_ref_ok = (not rec_pending_ref) or (rec_pending_ref == expected_pending_ref)
    if "lint_hash" in receipt and "test_hash" in receipt and "env_hash" in receipt:
        lint_ok_step2 = (
            (receipt.get("lint_hash") == lint_hash)
            if (bool(receipt.get("lint_from_manifest")) or bool(eff_lint_cmds))
            else True
        )
        test_ok_step2 = (
            (receipt.get("test_hash") == test_hash)
            if (bool(receipt.get("test_from_manifest")) or bool(eff_test_cmds))
            else True
        )
        env_ok_step2 = (
            (receipt.get("env_hash") == env_hash)
            if (bool(receipt.get("env_from_manifest")) or bool(eff_env))
            else True
        )
        cmds_ok_step2 = lint_ok_step2 and test_ok_step2 and env_ok_step2
    else:
        cmds_from_manifest_r1 = bool(receipt.get("cmds_from_manifest"))
        has_cmds_r2 = bool(eff_lint_cmds or eff_test_cmds or eff_env)
        cmds_ok_step2 = (
            (receipt.get("cmds_hash") == cmds_hash)
            if (cmds_from_manifest_r1 or has_cmds_r2)
            else True
        )
    if (
        receipt.get("token") != confirm_token.strip()
        or receipt.get("pre_wave") != pre_sha
        or receipt.get("tree_oid") != expected_tree_oid
        or receipt.get("manifest_hash") != manifest_hash
        or receipt.get("locks_hash") != locks_hash
        or not branch_ok
        or not pending_ref_ok
        or not cmds_ok_step2
        or not tree_valid
        or not log_valid
    ):
        return 2, {
            "action": "merge-wave",
            "wave": "red",
            "status": "BOUNCE",
            "pre_wave": pre_sha[:12],
            "reason": (
                "TOKEN_MISMATCH: Run 1 receipt/manifest/locks/log/pre_wave check failed; "
                "re-run red wave without --confirm-token"
            ),
        }

    if not acquire_inflight_marker(
        inflight_p,
        {
            "wave": "red-confirm",
            "pre_wave": pre_sha,
            "orig_branch": cur_branch,
            "orig_branch_ref": cur_branch_ref,
            "pid": os.getpid(),
        },
    ):
        return 2, {
            "action": "merge-wave",
            "wave": "red",
            "status": "BLOCKED",
            "reason": (
                f"concurrent or interrupted RED_WAVE already holds `{inflight_p.relative_to(repo).as_posix()}`; "
                "wait for completion or run `rollback-wave`"
            ),
        }
    try:
        ct_proc = run_git(
            repo,
            ["-c", "commit.gpgsign=false", "commit-tree", expected_tree_oid, "-p", pre_sha, "-m", commit_msg],
        )
        if ct_proc.returncode != 0:
            raise RuntimeError(f"git commit-tree failed: {ct_proc.stderr.strip()}")
        red_sha = ct_proc.stdout.strip()
        if cur_branch_ref:
            upd = run_git(repo, ["update-ref", cur_branch_ref, red_sha, pre_sha])
            if upd.returncode != 0:
                raise RuntimeError(
                    f"git update-ref {cur_branch_ref} {red_sha[:12]} {pre_sha[:12]} failed: {upd.stderr.strip()}"
                )
            rst = run_git(repo, ["reset", "--hard", red_sha])
            if rst.returncode != 0:
                run_git(repo, ["update-ref", cur_branch_ref, pre_sha, red_sha])
                run_git(repo, ["reset", "--hard", pre_sha])
                raise RuntimeError(f"git reset --hard {red_sha[:12]} failed: {rst.stderr.strip()}")
        else:
            cur_head_now = run_git(repo, ["rev-parse", "HEAD"])
            if cur_head_now.returncode != 0 or cur_head_now.stdout.strip() != pre_sha:
                raise RuntimeError(
                    f"detached HEAD moved concurrently from `{pre_sha[:12]}`; aborting RED_WAVE commit"
                )
            rst = run_git(repo, ["reset", "--hard", red_sha])
            if rst.returncode != 0:
                run_git(repo, ["reset", "--hard", pre_sha])
                raise RuntimeError(f"git reset --hard {red_sha[:12]} failed: {rst.stderr.strip()}")
        # Always delete ONLY the deterministically derived pending ref (never trust receipt["pending_ref"]).
        run_git(repo, ["update-ref", "-d", expected_pending_ref])
        receipt_p.unlink(missing_ok=True)
    finally:
        inflight_p.unlink(missing_ok=True)
    return 0, {
        "action": "merge-wave",
        "wave": "red",
        "status": "PASS",
        "pre_wave": pre_sha[:12],
        "commit": red_sha[:7],
        "commit_full": red_sha,
        "locked_files": sorted({f for s in resolved_shards for f in s["files"]}),
    }


def _trial_red_wave(
    repo: Path,
    *,
    pre_sha: str,
    resolved_shards: list[dict],
    locked_files: set[str],
    extra_protected: set[str],
    manifest_cfg: dict,
    manifest_hash: str,
    locks_hash: str,
    lint_hash: str,
    test_hash: str,
    env_hash: str,
    cmds_hash: str,
    eff_lint_cmds: list[str | list[str]],
    eff_test_cmds: list[str | list[str]],
    eff_env: dict[str, str | None],
    eff_collect_all_lint: bool,
    timeout_sec: int,
) -> tuple[int, dict]:
    inflight_p = red_inflight_path(repo)
    orig_branch = current_branch_name(repo)
    orig_branch_ref = current_branch_ref(repo)
    if not acquire_inflight_marker(
        inflight_p,
        {
            "wave": "red",
            "pre_wave": pre_sha,
            "orig_branch": orig_branch,
            "orig_branch_ref": orig_branch_ref,
            "pid": os.getpid(),
        },
    ):
        return 2, {
            "action": "merge-wave",
            "wave": "red",
            "status": "BLOCKED",
            "reason": (
                f"concurrent or interrupted RED_WAVE already holds `{inflight_p.relative_to(repo).as_posix()}`; "
                "wait for completion or run `rollback-wave`"
            ),
        }
    try:
        det = run_git(repo, ["checkout", "--detach", pre_sha])
        if det.returncode != 0:
            raise RuntimeError(f"failed to detach HEAD for RED_WAVE trial: {det.stderr.strip()}")

        ok_merge, conflict = apply_shards_squash(repo, resolved_shards)
        if not ok_merge:
            return 2, {
                "action": "merge-wave",
                "wave": "red",
                "status": "CONFLICT",
                "pre_wave": pre_sha[:12],
                "conflict": conflict,
            }
        tree_proc = run_git(repo, ["rev-parse", "HEAD^{tree}"])
        if tree_proc.returncode != 0:
            raise RuntimeError(f"failed to read merged tree OID: {tree_proc.stderr.strip()}")
        tree_oid = tree_proc.stdout.strip()

        post_v, red_changed = post_merge_path_audit(
            repo, pre_sha, resolved_shards, locked_files, extra_protected
        )
        if post_v:
            return 2, {
                "action": "merge-wave",
                "wave": "red",
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "violations": post_v,
            }
        if not red_changed:
            return 2, {
                "action": "merge-wave",
                "wave": "red",
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "reason": f"red wave produced zero net diff against {pre_sha[:12]} (EMPTY_WAVE)",
            }

        pre_cmd_head = run_git(repo, ["rev-parse", "HEAD"]).stdout.strip()
        pre_heads = snapshot_head_refs(repo)

        lint_ok, lint_checks, lint_log = run_cmd_sequence(
            repo,
            eff_lint_cmds,
            timeout_sec,
            expect_nonzero=False,
            env_overrides=eff_env,
            continue_on_fail=eff_collect_all_lint,
        )
        if not lint_ok:
            log_path = write_log(repo, "red-lint", lint_log)
            drifted_sha = check_branch_drift(repo, orig_branch_ref, pre_sha)
            if drifted_sha:
                return branch_drift_payload(
                    action="merge-wave",
                    wave="red",
                    pre_sha=pre_sha,
                    orig_branch=orig_branch,
                    orig_branch_ref=orig_branch_ref,
                    drifted_sha=drifted_sha,
                    checks=lint_checks,
                    log_path=log_path,
                )
            return 2, {
                "action": "merge-wave",
                "wave": "red",
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "reason": "red wave failed static/lint gate (must be lint-clean before locking)",
                "checks": lint_checks,
                "log_path": str(log_path),
            }
        test_ok, test_checks, test_log = run_cmd_sequence(
            repo, eff_test_cmds, timeout_sec, expect_nonzero=True, env_overrides=eff_env
        )
        full_log = f"{lint_log}\n{test_log}".strip()
        log_path = write_log(repo, "red-verify", full_log)
        drifted_sha, integrity_issues = check_post_cmd_integrity(
            repo,
            pre_sha=pre_sha,
            pre_cmd_head=pre_cmd_head,
            pre_cmd_tree=tree_oid,
            orig_branch_ref=orig_branch_ref,
            pre_heads=pre_heads,
        )
        if drifted_sha:
            return branch_drift_payload(
                action="merge-wave",
                wave="red",
                pre_sha=pre_sha,
                orig_branch=orig_branch,
                orig_branch_ref=orig_branch_ref,
                drifted_sha=drifted_sha,
                checks=[*lint_checks, *test_checks],
                log_path=log_path,
            )
        if not test_ok:
            any_spawn_fail = any(c.get("spawn_failed") for c in test_checks)
            reason = (
                "red wave test command failed to spawn (missing executable — NOT a valid red test)"
                if any_spawn_fail
                else "red wave test exited 0 (unexpected green) or timed out"
            )
            return 2, {
                "action": "merge-wave",
                "wave": "red",
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "reason": reason,
                "checks": [*lint_checks, *test_checks],
                "log_path": str(log_path),
            }
        if integrity_issues:
            return 2, {
                "action": "merge-wave",
                "wave": "red",
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "reason": (
                    "red wave gate commands mutated git HEAD, refs, or tree "
                    f"({'; '.join(integrity_issues)}; forbidden)"
                ),
                "checks": [*lint_checks, *test_checks],
                "log_path": str(log_path),
            }
        red_tracked_dirty = get_dirty_paths(repo, ignore_work_dir=True, tracked_only=True)
        if red_tracked_dirty:
            return 2, {
                "action": "merge-wave",
                "wave": "red",
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "reason": (
                    f"red wave gate commands mutated tracked files or index ({red_tracked_dirty[0]}); "
                    "rolled back cleanly"
                ),
                "checks": [*lint_checks, *test_checks],
                "log_path": str(log_path),
            }

        pin_ct = run_git(
            repo,
            ["-c", "commit.gpgsign=false", "commit-tree", tree_oid, "-p", pre_sha, "-m", "kratos-red-pending"],
        )
        if pin_ct.returncode != 0:
            raise RuntimeError(f"failed to create pending red anchor commit: {pin_ct.stderr.strip()}")
        pending_ref = red_pending_ref(tree_oid)
        pin = run_git(repo, ["update-ref", pending_ref, pin_ct.stdout.strip()])
        if pin.returncode != 0:
            raise RuntimeError(f"failed to pin pending red ref `{pending_ref}`: {pin.stderr.strip()}")
        prune_pending_red_refs_for_pre_wave(repo, pre_sha, keep_ref=pending_ref)
        log_hash = hashlib.sha256(log_path.read_bytes()).hexdigest()[:16]
        token = f"{tree_oid}:{log_hash}"
        receipt_p = red_receipt_path(repo, tree_oid)
        receipt_p.write_text(
            json.dumps(
                {
                    "pre_wave": pre_sha,
                    "orig_branch": orig_branch,
                    "orig_branch_ref": orig_branch_ref,
                    "tree_oid": tree_oid,
                    "log_hash": log_hash,
                    "log_path": str(log_path),
                    "token": token,
                    "manifest_hash": manifest_hash,
                    "locks_hash": locks_hash,
                    "cmds_hash": cmds_hash,
                    "lint_hash": lint_hash,
                    "test_hash": test_hash,
                    "env_hash": env_hash,
                    "lint_from_manifest": bool(manifest_cfg["lint_cmds"]),
                    "test_from_manifest": bool(manifest_cfg["test_cmds"]),
                    "env_from_manifest": bool(manifest_cfg["env"]),
                    "cmds_from_manifest": bool(
                        manifest_cfg["lint_cmds"] or manifest_cfg["test_cmds"] or manifest_cfg["env"]
                    ),
                    "pending_ref": pending_ref,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return 0, {
            "action": "merge-wave",
            "wave": "red",
            "status": "AWAITING_CONFIRM",
            "pre_wave": pre_sha[:12],
            "confirm_token": token,
            "locked_candidate_files": sorted({f for s in resolved_shards for f in s["files"]}),
            "checks": [*lint_checks, *test_checks],
            "log_path": str(log_path),
            "next": (
                "Inspect failure tail to verify real assertion/stub failure (not ImportError/syntax error), "
                f'then re-run with `--wave red --confirm-token {token} --message "<commit-msg>"` to commit `<red_sha>`.'
            ),
        }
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


def run_red_wave(
    repo: Path,
    *,
    pre_sha: str,
    resolved_shards: list[dict],
    all_lock_refs: list[str],
    locked_files: set[str],
    extra_protected: set[str],
    manifest_cfg: dict,
    eff_lint_cmds: list[str | list[str]],
    eff_test_cmds: list[str | list[str]],
    eff_env: dict[str, str | None],
    eff_collect_all_lint: bool,
    commit_msg: str,
    confirm_token: str,
    timeout_sec: int,
) -> tuple[int, dict]:
    """Dispatch explicit RED_WAVE Run 2 confirmation vs Run 1 detached trial."""
    manifest_hash = stable_hash([(s["worker"], s["commit"], s["allow"]) for s in resolved_shards])
    locks_hash = stable_hash(sorted(all_lock_refs))
    lint_hash = stable_hash(eff_lint_cmds)
    test_hash = stable_hash(eff_test_cmds)
    env_hash = stable_hash(eff_env)
    cmds_hash = stable_hash({"lint": eff_lint_cmds, "test": eff_test_cmds, "env": eff_env})

    if confirm_token:
        return _confirm_red_wave(
            repo,
            pre_sha=pre_sha,
            resolved_shards=resolved_shards,
            manifest_hash=manifest_hash,
            locks_hash=locks_hash,
            lint_hash=lint_hash,
            test_hash=test_hash,
            env_hash=env_hash,
            cmds_hash=cmds_hash,
            eff_lint_cmds=eff_lint_cmds,
            eff_test_cmds=eff_test_cmds,
            eff_env=eff_env,
            commit_msg=commit_msg,
            confirm_token=confirm_token,
        )
    return _trial_red_wave(
        repo,
        pre_sha=pre_sha,
        resolved_shards=resolved_shards,
        locked_files=locked_files,
        extra_protected=extra_protected,
        manifest_cfg=manifest_cfg,
        manifest_hash=manifest_hash,
        locks_hash=locks_hash,
        lint_hash=lint_hash,
        test_hash=test_hash,
        env_hash=env_hash,
        cmds_hash=cmds_hash,
        eff_lint_cmds=eff_lint_cmds,
        eff_test_cmds=eff_test_cmds,
        eff_env=eff_env,
        eff_collect_all_lint=eff_collect_all_lint,
        timeout_sec=timeout_sec,
    )
