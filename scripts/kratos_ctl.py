#!/usr/bin/env python3
"""Kratos Wave Controller (`kratos_ctl.py`): stateless single-lane Git merge & rollback CLI.

Pure Python stdlib + `git` CLI (zero external deps, zero language wordlists, zero Markdown writes).
Handles mechanical `/swarm` integrator Git wave operations safely across Windows/POSIX:
  - `merge-wave`     Pre-flight allowlist/governance/lock/overlap checks, sequential `--squash`,
                     isolated detached-worktree 2-step token-bound `red` verification, `verify_scope`
                     audit for `green`, optional `--collect-all-lint` full lint collection, command
                     execution with tree-kill timeout, atomic commit or clean rollback.
  - `preflight`      Non-committing streaming preflight of 1..K arrived shards on detached HEAD
                     (reuses warm incremental cache, collects all lint failures by default, never
                     moves branch ref or emits tokens, always rolls back cleanly).
  - `rollback-wave`  Idempotent cross-OS reset to `<PRE_WAVE>`, `SQUASH_MSG` removal,
                     `git clean -fd -e .work/`, and optional `--rerun-cmd` baseline fact check.
  - `salvage`        Cross-OS worktree salvage on child 240K hard yield: checks `[red_lock]`,
                     builds binary diff in a temporary index (works with/without `.work/` in
                     `.gitignore`), preserves prior patch, resets tracked files, removes only
                     captured untracked files, and verifies `git apply --check`.

Exit codes:
  0 = PASS, PREFLIGHT_PASS, or AWAITING_CONFIRM (clean `red` wave Run 1 awaiting log review)
  2 = BOUNCE / CONFLICT / BLOCKED (mechanical rejection or gate failure; worktree kept clean)
  1 = ERROR (invalid args, bad manifest/SHA, missing repo/git)
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _kratos.git_core import (  # noqa: E402, F401
    norm_repo_path,
    resolve_repo_root,
    run_git,
)
from _kratos.git_state import (  # noqa: E402, F401
    RED_PENDING_REF_PREFIX,
    acquire_inflight_marker,
    branch_drift_payload,
    check_post_cmd_integrity,
    current_branch_name,
    current_branch_ref,
    get_dirty_paths,
    prune_pending_red_refs_for_pre_wave,
    reattach_branch_if_needed,
    rollback_wave,
    wave_inflight_path,
)
from _kratos.manifest import (  # noqa: E402, F401
    apply_shards_squash,
    is_governance_path,
    load_manifest,
    post_merge_path_audit,
)
from _kratos.proc import (  # noqa: E402, F401
    run_cmd_sequence,
    run_shell_command,
    write_log,
)
from _kratos.salvage import salvage_worktree  # noqa: E402, F401
from _kratos.wave_common import audit_green_wave_scope, prepare_wave_context  # noqa: E402
from _kratos.wave_preflight import preflight_wave  # noqa: E402, F401
from _kratos.wave_red import TOKEN_RE, run_red_wave  # noqa: E402, F401


class KratosCtlArgParser(argparse.ArgumentParser):
    """Ensure CLI usage errors exit 1, never colliding with BOUNCE/CONFLICT exit 2."""

    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        print(
            f"[kratos_ctl] invalid arguments: {message}\n"
            "Next: run with --help for valid subcommands and flags.",
            file=sys.stderr,
        )
        raise SystemExit(1)


def merge_wave(
    repo: Path,
    *,
    wave: str,
    manifest_path: Path,
    lint_cmds: list[str],
    test_cmds: list[str],
    locked_from: list[str],
    locks_from_plan: list[str],
    message: str,
    confirm_token: str,
    timeout_sec: int,
    collect_all_lint: bool = False,
) -> tuple[int, dict]:
    ctx, early = prepare_wave_context(
        repo,
        action="merge-wave",
        wave=wave,
        manifest_path=manifest_path,
        lint_cmds=lint_cmds,
        test_cmds=test_cmds,
        locked_from=locked_from,
        locks_from_plan=locks_from_plan,
        confirm_token=confirm_token,
    )
    if early is not None:
        return early
    assert ctx is not None

    manifest_cfg = ctx["manifest_cfg"]
    eff_lint_cmds = ctx["eff_lint_cmds"]
    eff_test_cmds = ctx["eff_test_cmds"]
    eff_env = ctx["eff_env"]
    eff_collect_all_lint = bool(collect_all_lint) or bool(manifest_cfg["collect_all_lint"])
    pre_sha = ctx["pre_sha"]
    all_lock_refs = ctx["all_lock_refs"]
    locked_files = ctx["locked_files"]
    extra_protected = ctx["extra_protected"]
    resolved_shards = ctx["resolved_shards"]
    commit_msg = message.strip() or f"chore(kratos): merge {wave} wave ({len(resolved_shards)} shard(s))"

    if wave == "red":
        return run_red_wave(
            repo,
            pre_sha=pre_sha,
            resolved_shards=resolved_shards,
            all_lock_refs=all_lock_refs,
            locked_files=locked_files,
            extra_protected=extra_protected,
            manifest_cfg=manifest_cfg,
            eff_lint_cmds=eff_lint_cmds,
            eff_test_cmds=eff_test_cmds,
            eff_env=eff_env,
            eff_collect_all_lint=eff_collect_all_lint,
            commit_msg=commit_msg,
            confirm_token=confirm_token,
            timeout_sec=timeout_sec,
        )

    # SKELETON & GREEN WAVES: detached-HEAD trial + atomic O_EXCL wave-inflight.json sentinel.
    orig_branch = current_branch_name(repo)
    orig_branch_ref = current_branch_ref(repo)
    wave_inflight_p = wave_inflight_path(repo)
    if not acquire_inflight_marker(
        wave_inflight_p,
        {
            "action": "merge-wave",
            "wave": wave,
            "pre_wave": pre_sha,
            "orig_branch": orig_branch,
            "orig_branch_ref": orig_branch_ref,
            "pid": os.getpid(),
        },
    ):
        return 2, {
            "action": "merge-wave",
            "wave": wave,
            "status": "BLOCKED",
            "reason": (
                f"concurrent or interrupted WAVE already holds `{wave_inflight_p.relative_to(repo).as_posix()}`; "
                "wait for completion or run `rollback-wave`"
            ),
        }
    committed_final = False
    try:
        det = run_git(repo, ["checkout", "--detach", pre_sha])
        if det.returncode != 0:
            raise RuntimeError(f"failed to detach HEAD for {wave} wave: {det.stderr.strip()}")

        ok_merge, conflict = apply_shards_squash(repo, resolved_shards)
        if not ok_merge:
            return 2, {
                "action": "merge-wave",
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
                "action": "merge-wave",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "violations": post_v,
            }
        if not wave_changed:
            return 2, {
                "action": "merge-wave",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "reason": f"{wave} wave produced zero net diff against {pre_sha[:12]} (EMPTY_WAVE)",
            }

        pre_wave_locked_notices: list[dict] = []
        if wave == "green" and (all_lock_refs or locks_from_plan):
            blocking_flags, pre_wave_locked_notices = audit_green_wave_scope(
                repo,
                pre_sha=pre_sha,
                wave_changed=wave_changed,
                locked_from=locked_from,
                locks_from_plan=locks_from_plan,
                inflight_marker_name="wave-inflight.json",
            )
            if blocking_flags:
                return 2, {
                    "action": "merge-wave",
                    "wave": "green",
                    "status": "BOUNCE",
                    "pre_wave": pre_sha[:12],
                    "reason": "verify_scope flagged locked-test or protocol-gate violation before build",
                    "red_flags": blocking_flags,
                }

        pre_cmd_head = run_git(repo, ["rev-parse", "HEAD"]).stdout.strip()
        pre_cmd_tree_proc = run_git(repo, ["rev-parse", "HEAD^{tree}"])
        if pre_cmd_tree_proc.returncode != 0:
            raise RuntimeError(f"failed to read merged tree OID: {pre_cmd_tree_proc.stderr.strip()}")
        pre_cmd_tree = pre_cmd_tree_proc.stdout.strip()

        lint_ok, lint_checks, lint_log = run_cmd_sequence(
            repo,
            eff_lint_cmds,
            timeout_sec,
            expect_nonzero=False,
            env_overrides=eff_env,
            continue_on_fail=eff_collect_all_lint,
        )
        if lint_ok:
            test_ok, test_checks, test_log = run_cmd_sequence(
                repo,
                eff_test_cmds,
                timeout_sec,
                expect_nonzero=False,
                env_overrides=eff_env,
                continue_on_fail=False,
            )
        else:
            test_ok, test_checks, test_log = False, [], ""
        cmds_ok = lint_ok and (test_ok if eff_test_cmds else True)
        checks = [*lint_checks, *test_checks]
        cmd_log = "\n".join(c for c in (lint_log, test_log) if c)
        log_path = write_log(repo, wave, cmd_log) if (eff_lint_cmds or eff_test_cmds) else None

        drifted_sha, integrity_issues = check_post_cmd_integrity(
            repo,
            pre_sha=pre_sha,
            pre_cmd_head=pre_cmd_head,
            pre_cmd_tree=pre_cmd_tree,
            orig_branch_ref=orig_branch_ref,
        )
        if drifted_sha:
            return branch_drift_payload(
                action="merge-wave",
                wave=wave,
                pre_sha=pre_sha,
                orig_branch=orig_branch,
                orig_branch_ref=orig_branch_ref,
                drifted_sha=drifted_sha,
                checks=checks,
                log_path=log_path,
            )

        if not cmds_ok:
            reason = (
                f"{wave} wave lint gate failed (skipped {len(eff_test_cmds)} test command(s); rolled back cleanly to {pre_sha[:12]})"
                if (not lint_ok and eff_test_cmds)
                else f"{wave} wave gate command failed (rolled back cleanly to {pre_sha[:12]})"
            )
            return 2, {
                "action": "merge-wave",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "reason": reason,
                "checks": checks,
                "log_path": str(log_path) if log_path else None,
            }

        if integrity_issues:
            return 2, {
                "action": "merge-wave",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "reason": (
                    "gate commands mutated HEAD, git refs, or committed tree during wave verification "
                    f"({'; '.join(integrity_issues)}; forbidden; rolled back cleanly to {pre_sha[:12]})"
                ),
                "checks": checks,
                "log_path": str(log_path) if log_path else None,
            }

        post_dirty = get_dirty_paths(repo, ignore_work_dir=True)
        if post_dirty:
            return 2, {
                "action": "merge-wave",
                "wave": wave,
                "status": "BOUNCE",
                "pre_wave": pre_sha[:12],
                "reason": (
                    f"gate commands left dirty worktree ({post_dirty[0]}); "
                    "lint_cmds/test_cmds must be check-only (format in shard before committing); "
                    "rolled back cleanly"
                ),
                "checks": checks,
                "log_path": str(log_path) if log_path else None,
            }

        ct_proc = run_git(
            repo,
            ["-c", "commit.gpgsign=false", "commit-tree", pre_cmd_tree, "-p", pre_sha, "-m", commit_msg],
        )
        if ct_proc.returncode != 0:
            raise RuntimeError(f"git commit-tree failed: {ct_proc.stderr.strip()}")
        final_sha = ct_proc.stdout.strip()
        if orig_branch_ref:
            upd = run_git(repo, ["update-ref", orig_branch_ref, final_sha, pre_sha])
            if upd.returncode != 0:
                raise RuntimeError(
                    f"git update-ref {orig_branch_ref} {final_sha[:12]} {pre_sha[:12]} failed: {upd.stderr.strip()}"
                )
            try:
                reattach_branch_if_needed(repo, orig_branch, orig_branch_ref=orig_branch_ref)
            except BaseException:
                run_git(repo, ["update-ref", orig_branch_ref, pre_sha, final_sha])
                raise
        else:
            rst = run_git(repo, ["reset", "--hard", final_sha])
            if rst.returncode != 0:
                raise RuntimeError(f"git reset --hard {final_sha[:12]} failed: {rst.stderr.strip()}")
        committed_final = True
        wave_inflight_p.unlink(missing_ok=True)
        prune_pending_red_refs_for_pre_wave(repo, pre_sha)
    finally:
        if not committed_final:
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

    res: dict = {
        "action": "merge-wave",
        "wave": wave,
        "status": "PASS",
        "pre_wave": pre_sha[:12],
        "commit": final_sha[:7],
        "commit_full": final_sha,
        "checks": checks,
        "log_path": str(log_path) if log_path else None,
    }
    if pre_wave_locked_notices:
        res["pre_wave_locked_notices"] = pre_wave_locked_notices
    return 0, res


def render_summary(data: dict) -> str:
    ctx = " ".join(p for p in (data.get("action", ""), data.get("wave", "")) if p)
    lines = [f"STATUS: {data['status']} ({ctx})" if ctx else f"STATUS: {data['status']}"]
    if data.get("pre_wave"):
        lines.append(f"PRE_WAVE: {data['pre_wave']}")
    if data.get("base_head"):
        lines.append(f"BASE_HEAD: {data['base_head']}")
    if data.get("patch_path"):
        lines.append(
            f"PATCH: {data['patch_path']} ({data.get('patch_bytes', 0)} bytes, "
            f"{data.get('files_count', 0)} file(s), apply_check={'OK' if data.get('apply_check_ok') else 'WARN'})"
        )
    if data.get("prev_patch_path"):
        lines.append(f"PREV_PATCH: {data['prev_patch_path']}")
    if data.get("index_patch_path"):
        lines.append(f"INDEX_PATCH: {data['index_patch_path']}")
    if data.get("branch_drifted_to"):
        lines.append(f"BRANCH_DRIFTED_TO: {data['branch_drifted_to']} (preserved; inspect git diff!)")
    if data.get("head_unchanged"):
        lines.append(f"HEAD_UNCHANGED: {data['head_unchanged']} (diagnostic only; not committed)")
    if data.get("shards"):
        lines.append(f"SHARDS ({len(data['shards'])}): {', '.join(data['shards'][:8])}")
    if data.get("commit"):
        lines.append(f"COMMIT: {data['commit']}")
    if data.get("confirm_token"):
        lines.append(f"CONFIRM_TOKEN: {data['confirm_token']}")
    if data.get("locked_files"):
        lines.append(f"LOCKED_FILES ({len(data['locked_files'])}): {', '.join(data['locked_files'][:6])}")
    if data.get("locked_candidate_files"):
        lines.append(
            f"CANDIDATE_FILES ({len(data['locked_candidate_files'])}): "
            f"{', '.join(data['locked_candidate_files'][:6])}"
        )
    if data.get("reason"):
        lines.append(f"REASON: {data['reason']}")
    for v in data.get("violations", [])[:5]:
        lines.append(f"VIOLATION [{v['code']}]: {v['detail']}")
    for rf in data.get("red_flags", [])[:5]:
        lines.append(f"RED_FLAG [{rf['type']}]: {rf['detail']}")
    if data.get("pre_wave_locked_notices"):
        notice_files = sorted({str(n.get("file", "")) for n in data["pre_wave_locked_notices"] if n.get("file")})
        lines.append(
            f"PRE_WAVE_LOCKED_NOTICES ({len(notice_files)}): {', '.join(notice_files[:6])} "
            "(pre-dated PRE_WAVE; verify [TEST_DISPUTE] / git notes in cold e2a-verifier)"
        )
    if data.get("conflict"):
        c = data["conflict"]
        lines.append(
            f"CONFLICT: worker={c['worker']} commit={c['commit']} files={c.get('conflict_files', [])}"
        )
    checks_all = data.get("checks", [])
    if len(checks_all) <= 4:
        checks_to_show = checks_all
        omitted_passing = 0
    else:
        must_show = [c for c in checks_all if (not c["passed"] or c["expected"] == "non-zero")]
        passing_only = [c for c in checks_all if c["passed"] and c["expected"] != "non-zero"]
        kept_passing = passing_only[:2]
        omitted_passing = len(passing_only) - len(kept_passing)
        checks_to_show = [*kept_passing, *must_show]
    for chk in checks_to_show:
        state = "OK" if chk["passed"] else "FAIL"
        lines.append(f"CHECK [{state} exit={chk['exit_code']}]: {chk['command']}")
        if (not chk["passed"] or chk["expected"] == "non-zero") and chk.get("tail"):
            for tl in chk["tail"][-8:]:
                lines.append(f"  | {tl[:140]}")
    if omitted_passing > 0:
        lines.append(f"CHECKS_OMITTED: {omitted_passing} additional passing check(s) (see LOG)")
    if data.get("pre_wave_check"):
        pw = data["pre_wave_check"]
        lines.append(f"PRE_WAVE_CHECK: {pw['result']} (exit={pw['exit_code']}) — {pw['command']}")
        for tl in pw.get("tail", [])[-8:]:
            lines.append(f"  | {tl[:140]}")
        if pw.get("log_path"):
            lines.append(f"LOG: {pw['log_path']}")
    if data.get("log_path"):
        lines.append(f"LOG: {data['log_path']}")
    if data.get("next"):
        lines.append(f"NEXT: {data['next']}")
    return "\n".join(lines)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    ap = KratosCtlArgParser(
        description="Kratos stateless single-lane /swarm Git wave controller (zero Markdown writes)"
    )
    sub = ap.add_subparsers(dest="subcommand", required=True)

    pm = sub.add_parser("merge-wave", help="Pre-flight, squash-merge, verify, and atomically commit or roll back a wave")
    pm.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    pm.add_argument("--wave", required=True, choices=("skeleton", "red", "green"), help="Wave type")
    pm.add_argument("--manifest", required=True, help="JSON manifest path with immutable shard commit SHAs and allowlists")
    pm.add_argument("--lint-cmd", action="append", default=[], help="Static/lint command (must exit 0; repeatable)")
    pm.add_argument("--test-cmd", action="append", default=[], help="Test/gate command (green=exit 0, red=exit != 0; repeatable)")
    pm.add_argument("--locked-from", action="append", default=[], help="Existing red-lock commit SHA (repeatable)")
    pm.add_argument("--locks-from-plan", action="append", default=[], help="Read-only plan.md path for [red_lock] discovery")
    pm.add_argument("--message", default="", help="Final squashed commit message")
    pm.add_argument("--confirm-token", default="", help="Red-wave Run 2 token emitted by Run 1")
    pm.add_argument(
        "--collect-all-lint",
        action="store_true",
        help="Run all lint_cmds without stopping on first failure so multi-shard waves bounce all errors at once (still skips test_cmds and never commits on failure)",
    )
    pm.add_argument("--timeout", type=int, default=300, help="Per-command timeout in seconds (default: 300)")
    pm.add_argument("--json", action="store_true", help="Emit machine-readable JSON")

    pf = sub.add_parser(
        "preflight",
        help="Non-committing detached-HEAD preflight for 1..K arrived shards on warm inherit cache (always rolls back)",
    )
    pf.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    pf.add_argument("--wave", default="green", choices=("skeleton", "red", "green"), help="Wave mode (default: green)")
    pf.add_argument("--manifest", required=True, help="JSON manifest path with 1..K immutable shard commit SHAs")
    pf.add_argument("--lint-cmd", action="append", default=[], help="Static/lint command (must exit 0; repeatable)")
    pf.add_argument("--test-cmd", action="append", default=[], help="Scoped test command (green/skeleton=exit 0, red=exit != 0; repeatable)")
    pf.add_argument("--locked-from", action="append", default=[], help="Existing red-lock commit SHA (repeatable)")
    pf.add_argument("--locks-from-plan", action="append", default=[], help="Read-only plan.md path for [red_lock] discovery")
    pf.add_argument(
        "--collect-all-lint",
        action="store_true",
        help="Run all lint_cmds (and all test_cmds once lint passes) without stopping on first failure; default true in preflight unless manifest sets collect_all_lint=false",
    )
    pf.add_argument("--timeout", type=int, default=300, help="Per-command timeout in seconds (default: 300)")
    pf.add_argument("--json", action="store_true", help="Emit machine-readable JSON")

    pr = sub.add_parser("rollback-wave", help="Idempotently reset to <PRE_WAVE>, delete SQUASH_MSG, clean except .work/")
    pr.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    pr.add_argument("--pre-wave", required=True, help="Commit SHA to restore")
    pr.add_argument("--rerun-cmd", default="", help="Optional command to run once on clean <PRE_WAVE> for baseline fact check")
    pr.add_argument(
        "--prune-pending-refs",
        action="store_true",
        help="Force-prune refs/kratos/red-pending/* even when recovering from a preflight-only interruption",
    )
    pr.add_argument("--timeout", type=int, default=300, help="Timeout in seconds (default: 300)")
    pr.add_argument("--json", action="store_true", help="Emit machine-readable JSON")

    ps = sub.add_parser(
        "salvage",
        help="Safely capture uncommitted edits to .work/<track_id>/salvage.patch and reset tree (no wip: commits)",
    )
    ps.add_argument("--repo", default=".", help="Path to git repository (default: .)")
    ps.add_argument("--track", required=True, help="Concrete track ID slug for .work/<track_id>/salvage.patch")
    ps.add_argument("--locked-from", action="append", default=[], help="Existing red-lock commit SHA (repeatable)")
    ps.add_argument("--locks-from-plan", action="append", default=[], help="Read-only plan.md path for [red_lock] check")
    ps.add_argument("--json", action="store_true", help="Emit machine-readable JSON")

    args = ap.parse_args()
    try:
        repo_root = resolve_repo_root(Path(args.repo))
        if args.subcommand == "salvage":
            rc, data = salvage_worktree(
                repo_root,
                track_id=args.track,
                locked_from=args.locked_from,
                locks_from_plan=args.locks_from_plan,
            )
        elif args.subcommand == "rollback-wave":
            data = rollback_wave(
                repo_root,
                args.pre_wave,
                rerun_cmd=args.rerun_cmd,
                timeout_sec=args.timeout,
                prune_pending_refs=True if args.prune_pending_refs else None,
            )
            rc = 0
        elif args.subcommand == "preflight":
            rc, data = preflight_wave(
                repo_root,
                wave=args.wave,
                manifest_path=Path(args.manifest),
                lint_cmds=args.lint_cmd,
                test_cmds=args.test_cmd,
                locked_from=args.locked_from,
                locks_from_plan=args.locks_from_plan,
                timeout_sec=args.timeout,
                collect_all_lint=args.collect_all_lint,
            )
        else:
            rc, data = merge_wave(
                repo_root,
                wave=args.wave,
                manifest_path=Path(args.manifest),
                lint_cmds=args.lint_cmd,
                test_cmds=args.test_cmd,
                locked_from=args.locked_from,
                locks_from_plan=args.locks_from_plan,
                message=args.message,
                confirm_token=args.confirm_token,
                timeout_sec=args.timeout,
                collect_all_lint=args.collect_all_lint,
            )
    except Exception as exc:  # noqa: BLE001
        print(f"[kratos_ctl] error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(render_summary(data))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
