"""Git ref/worktree integrity guards, inflight sentinels, pending-ref pruning, and rollback."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time

from locked_tests import get_hidden_index_flags

from .git_core import run_git, split_lf_lines
from .proc import run_shell_command, tail_lines, write_log

RED_PENDING_REF_PREFIX = "refs/kratos/red-pending/"


def get_dirty_paths(
    repo: Path,
    *,
    ignore_work_dir: bool = False,
    tracked_only: bool = False,
) -> list[str]:
    proc = run_git(repo, ["status", "--porcelain", "-unormal"])
    if proc.returncode != 0:
        raise RuntimeError(f"git status failed: {proc.stderr.strip()}")
    dirty: list[str] = []
    for ln in split_lf_lines(proc.stdout):
        if not ln.strip():
            continue
        code = ln[:2]
        if tracked_only and code == "??":
            continue
        path_part = ln[3:].strip().strip('"').replace("\\", "/")
        if ignore_work_dir and code == "??" and (path_part == ".work" or path_part.startswith(".work/")):
            continue
        dirty.append(ln.strip())
    for flag_label, rel in get_hidden_index_flags(repo, run_git):
        tag = "S" if flag_label == "skip-worktree" else "h"
        dirty.append(f"{tag}  {rel} ({flag_label})")
    return dirty


def check_branch_drift(repo: Path, orig_branch_ref: str, pre_sha: str) -> str | None:
    """Return current SHA if `orig_branch_ref` still exists and moved away from `pre_sha`."""
    if not orig_branch_ref:
        return None
    chk = run_git(repo, ["rev-parse", "--verify", f"{orig_branch_ref}^{{commit}}"])
    if chk.returncode == 0:
        cur_sha = chk.stdout.strip()
        if cur_sha and cur_sha != pre_sha:
            return cur_sha
    return None


def branch_drift_payload(
    *,
    action: str,
    wave: str,
    pre_sha: str,
    orig_branch: str,
    orig_branch_ref: str,
    drifted_sha: str,
    checks: list[dict],
    log_path: Path | None,
    shards: list[str] | None = None,
) -> tuple[int, dict]:
    label = orig_branch or orig_branch_ref
    payload: dict = {
        "action": action,
        "wave": wave,
        "status": "BLOCKED",
        "pre_wave": pre_sha[:12],
        "branch_drifted_to": drifted_sha[:12],
        "branch_drifted_full": drifted_sha,
        "reason": (
            f"BRANCH_DRIFT: active branch `{label}` moved from `{pre_sha[:12]}` to `{drifted_sha[:12]}` "
            "during wave (rogue gate mutation or concurrent commit); branch ref preserved to avoid data loss — "
            f"inspect `git diff {pre_sha[:12]}..{drifted_sha[:12]}` and reset manually if unintended"
        ),
        "checks": checks,
        "log_path": str(log_path) if log_path else None,
    }
    if shards is not None:
        payload["shards"] = shards
    return 2, payload


def check_post_cmd_integrity(
    repo: Path,
    *,
    pre_sha: str,
    pre_cmd_head: str,
    pre_cmd_tree: str,
    orig_branch_ref: str,
) -> tuple[str | None, list[str]]:
    """Verify detached HEAD, tree OID, and orig_branch_ref were untouched by gate commands."""
    drifted_sha = check_branch_drift(repo, orig_branch_ref, pre_sha)
    if drifted_sha:
        return drifted_sha, [f"active branch `{orig_branch_ref}` drifted to `{drifted_sha[:12]}`"]
    issues: list[str] = []
    post_cmd_ref = current_branch_ref(repo)
    if post_cmd_ref:
        issues.append(f"HEAD attached to `{post_cmd_ref}`")
    post_head_proc = run_git(repo, ["rev-parse", "HEAD"])
    post_cmd_head = post_head_proc.stdout.strip() if post_head_proc.returncode == 0 else ""
    if post_cmd_head != pre_cmd_head:
        issues.append(f"HEAD moved from `{pre_cmd_head[:12]}` to `{post_cmd_head[:12] or '(missing)'}`")
    post_tree_proc = run_git(repo, ["rev-parse", "HEAD^{tree}"])
    post_cmd_tree = post_tree_proc.stdout.strip() if post_tree_proc.returncode == 0 else ""
    if post_cmd_tree != pre_cmd_tree:
        issues.append("HEAD tree mutated")
    if orig_branch_ref:
        sym_chk = run_git(repo, ["symbolic-ref", "-q", orig_branch_ref])
        if sym_chk.returncode == 0:
            issues.append(f"active branch `{orig_branch_ref}` turned into symbolic ref")
        orig_chk = run_git(repo, ["rev-parse", "--verify", f"{orig_branch_ref}^{{commit}}"])
        if orig_chk.returncode != 0:
            issues.append(f"active branch `{orig_branch_ref}` deleted")
    return None, issues


def red_receipt_path(repo: Path, tree_oid: str) -> Path:
    return repo / ".work" / "integrator" / f"red-token-{tree_oid[:16]}.json"


def red_inflight_path(repo: Path) -> Path:
    return repo / ".work" / "integrator" / "red-inflight.json"


def wave_inflight_path(repo: Path) -> Path:
    return repo / ".work" / "integrator" / "wave-inflight.json"


def preflight_inflight_path(repo: Path) -> Path:
    return repo / ".work" / "integrator" / "preflight-inflight.json"


def inflight_marker_paths(repo: Path) -> tuple[tuple[Path, str], ...]:
    return (
        (red_inflight_path(repo), "RED_WAVE"),
        (wave_inflight_path(repo), "WAVE"),
        (preflight_inflight_path(repo), "preflight"),
    )


def red_pending_ref(tree_oid: str) -> str:
    return f"{RED_PENDING_REF_PREFIX}{tree_oid[:16]}"


def stable_hash(payload: object) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def read_json_dict(path: Path) -> dict:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def acquire_inflight_marker(inflight_p: Path, payload: dict) -> bool:
    """Atomically create an inflight sentinel via O_CREAT|O_EXCL (returns False on concurrent clash)."""
    inflight_p.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    try:
        fd = os.open(str(inflight_p), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return False
    try:
        os.write(fd, raw)
    finally:
        os.close(fd)
    return True


def check_blocked_inflight(repo: Path, action: str, wave: str) -> dict | None:
    for inflight_p, marker_label in inflight_marker_paths(repo):
        if inflight_p.is_file():
            inf = read_json_dict(inflight_p)
            pre_hint = str(inf.get("pre_wave", "<PRE_WAVE>"))
            return {
                "action": action,
                "wave": wave,
                "status": "BLOCKED",
                "reason": (
                    f"interrupted {marker_label} left `{inflight_p.relative_to(repo).as_posix()}`; "
                    f"run `rollback-wave --pre-wave {pre_hint}` before running `{action}`"
                ),
            }
    return None


def current_branch_ref(repo: Path) -> str:
    sym = run_git(repo, ["symbolic-ref", "HEAD"])
    if sym.returncode == 0 and sym.stdout.strip():
        return sym.stdout.strip()
    return ""


def current_branch_name(repo: Path) -> str:
    ref = current_branch_ref(repo)
    if ref.startswith("refs/heads/"):
        return ref[len("refs/heads/") :]
    if ref:
        return ref
    return "HEAD"


def branch_ref_from_name(branch_name: str, explicit_ref: str = "") -> str:
    ref = explicit_ref.strip()
    if ref.startswith("refs/heads/"):
        return ref
    name = branch_name.strip()
    if not name or name == "HEAD":
        return ""
    if name.startswith("refs/heads/"):
        return name
    return f"refs/heads/{name}"


def reattach_branch_if_needed(
    repo: Path,
    orig_branch: str,
    *,
    orig_branch_ref: str = "",
    restore_sha: str = "",
) -> None:
    target_ref = branch_ref_from_name(orig_branch, orig_branch_ref)
    if not target_ref:
        return
    if current_branch_ref(repo):
        return
    sym_chk = run_git(repo, ["symbolic-ref", "-q", target_ref])
    if sym_chk.returncode == 0 and restore_sha:
        fix_sym = run_git(repo, ["update-ref", "--no-deref", target_ref, restore_sha])
        if fix_sym.returncode != 0:
            raise RuntimeError(
                f"git update-ref --no-deref {target_ref} {restore_sha[:12]} failed while restoring symref branch: "
                f"{fix_sym.stderr.strip()}"
            )
    ref_chk = run_git(repo, ["rev-parse", "--verify", f"{target_ref}^{{commit}}"])
    if ref_chk.returncode != 0:
        if not restore_sha:
            raise RuntimeError(
                f"branch ref `{target_ref}` no longer exists while restoring after detached wave."
            )
        mk = run_git(repo, ["update-ref", target_ref, restore_sha])
        if mk.returncode != 0:
            raise RuntimeError(
                f"git update-ref {target_ref} {restore_sha[:12]} failed while restoring deleted branch: "
                f"{mk.stderr.strip()}"
            )
    sym = run_git(repo, ["symbolic-ref", "HEAD", target_ref])
    if sym.returncode != 0:
        raise RuntimeError(
            f"git symbolic-ref HEAD {target_ref} failed while restoring branch: {sym.stderr.strip()}"
        )
    cur_sha = run_git(repo, ["rev-parse", "--verify", "HEAD^{commit}"])
    if cur_sha.returncode != 0 or current_branch_ref(repo) != target_ref:
        raise RuntimeError(f"failed to verify re-attached branch ref `{target_ref}`.")
    for attempt in range(3):
        rst = run_git(repo, ["reset", "--hard", cur_sha.stdout.strip()])
        if rst.returncode == 0:
            return
        if attempt < 2:
            time.sleep(0.3)
    raise RuntimeError(
        f"git reset --hard failed while syncing worktree to `{target_ref}`: {rst.stderr.strip()}"
    )


def prune_pending_red_refs_for_pre_wave(
    repo: Path,
    pre_sha: str,
    *,
    keep_ref: str = "",
) -> None:
    """Clean orphaned `refs/kratos/red-pending/*` rooted at `pre_sha` or any older ancestor of `pre_sha`."""
    ls = run_git(repo, ["for-each-ref", "--format=%(refname) %(objectname)", RED_PENDING_REF_PREFIX])
    if ls.returncode != 0:
        return
    for ln in split_lf_lines(ls.stdout):
        parts = ln.strip().split()
        if len(parts) != 2:
            continue
        refname, oid = parts
        if keep_ref and refname == keep_ref:
            continue
        par = run_git(repo, ["rev-list", "--parents", "-n", "1", oid])
        if par.returncode != 0:
            continue
        parents = par.stdout.strip().split()[1:]
        is_stale_ancestor = pre_sha in parents or any(
            run_git(repo, ["merge-base", "--is-ancestor", p, pre_sha]).returncode == 0
            for p in parents
        )
        if is_stale_ancestor:
            run_git(repo, ["update-ref", "-d", refname])
            tree_prefix = refname[len(RED_PENDING_REF_PREFIX) :]
            if tree_prefix:
                (repo / ".work" / "integrator" / f"red-token-{tree_prefix}.json").unlink(missing_ok=True)


def clear_hidden_index_flags(repo: Path) -> None:
    """Remove skip-worktree / assume-unchanged bits via `-z --stdin` (immune to Win32 32KB argv limit)."""
    hidden = get_hidden_index_flags(repo, run_git)
    if not hidden:
        return
    skip_paths = sorted({rel for flag, rel in hidden if flag == "skip-worktree"})
    assume_paths = sorted({rel for flag, rel in hidden if flag == "assume-unchanged"})
    if skip_paths:
        payload = ("\0".join(skip_paths) + "\0").encode("utf-8")
        run_git(repo, ["update-index", "--no-skip-worktree", "-z", "--stdin"], input_bytes=payload)
    if assume_paths:
        payload = ("\0".join(assume_paths) + "\0").encode("utf-8")
        run_git(repo, ["update-index", "--no-assume-unchanged", "-z", "--stdin"], input_bytes=payload)


def remove_squash_msg(repo: Path) -> bool:
    gp = run_git(repo, ["rev-parse", "--git-path", "SQUASH_MSG"])
    if gp.returncode != 0 or not gp.stdout.strip():
        return False
    raw = gp.stdout.strip()
    p = Path(raw)
    if not p.is_absolute():
        p = repo / p
    existed = p.exists()
    try:
        p.unlink(missing_ok=True)
    except OSError:
        time.sleep(0.2)
        p.unlink(missing_ok=True)
    return existed


def rollback_wave(
    repo: Path,
    pre_wave: str,
    *,
    orig_branch: str = "",
    orig_branch_ref: str = "",
    rerun_cmd: str = "",
    timeout_sec: int = 300,
    prune_pending_refs: bool | None = False,
    force_detach_on_mismatch: bool = False,
    preserve_concurrent_branch: bool = False,
    trust_caller_state: bool = False,
) -> dict:
    """Idempotently reset repo to `<pre_wave>`, remove `SQUASH_MSG`, clean untracked except `.work/`."""
    rev = run_git(repo, ["rev-parse", "--verify", f"{pre_wave}^{{commit}}"])
    if rev.returncode != 0:
        raise RuntimeError(
            f"invalid --pre-wave commit '{pre_wave}'. "
            "Next: pass a valid commit SHA from `git rev-parse HEAD`."
        )
    pre_sha = rev.stdout.strip()

    has_preflight_only = (
        preflight_inflight_path(repo).is_file()
        and not red_inflight_path(repo).is_file()
        and not wave_inflight_path(repo).is_file()
    )
    reattach_ref = branch_ref_from_name(orig_branch, orig_branch_ref)
    cur_ref = current_branch_ref(repo)
    if not trust_caller_state:
        for inflight_p, marker_label in inflight_marker_paths(repo):
            if not inflight_p.is_file():
                continue
            inflight_data = read_json_dict(inflight_p)
            inf_pre = str(inflight_data.get("pre_wave", "")).strip()
            if inf_pre and pre_sha != inf_pre:
                raise RuntimeError(
                    f"--pre-wave `{pre_sha[:12]}` does not match interrupted {marker_label} pre_wave `{inf_pre[:12]}` "
                    f"in `{inflight_p.relative_to(repo).as_posix()}`. "
                    f"Next: pass `--pre-wave {inf_pre}` to restore safely without advancing or rewinding branch history."
                )
            marker_ref = branch_ref_from_name(
                str(inflight_data.get("orig_branch", "")),
                str(inflight_data.get("orig_branch_ref", "")),
            )
            if marker_ref:
                if reattach_ref and reattach_ref != marker_ref:
                    raise RuntimeError(
                        f"conflicting interrupted inflight branches `{reattach_ref}` vs `{marker_ref}`. "
                        "Next: inspect `.work/integrator/*-inflight.json` before rollback."
                    )
                reattach_ref = marker_ref
    if reattach_ref and cur_ref and cur_ref != reattach_ref:
        if force_detach_on_mismatch:
            clear_hidden_index_flags(repo)
            det_rec = run_git(repo, ["checkout", "--detach", "-f", pre_sha])
            if det_rec.returncode != 0:
                raise RuntimeError(
                    f"failed to detach from hijacked branch `{cur_ref}` during rollback: {det_rec.stderr.strip()}"
                )
        else:
            raise RuntimeError(
                f"active branch `{current_branch_name(repo)}` does not match interrupted wave branch "
                f"`{reattach_ref[len('refs/heads/'):]}`. "
                f"Next: switch back or run `git checkout --detach {pre_sha[:12]}` before rollback."
            )
    elif not reattach_ref and cur_ref and force_detach_on_mismatch:
        clear_hidden_index_flags(repo)
        det_rec = run_git(repo, ["checkout", "--detach", "-f", pre_sha])
        if det_rec.returncode != 0:
            raise RuntimeError(
                f"failed to restore detached HEAD from `{cur_ref}` during rollback: {det_rec.stderr.strip()}"
            )
    elif preserve_concurrent_branch and reattach_ref and cur_ref == reattach_ref:
        head_now = run_git(repo, ["rev-parse", "HEAD"])
        if head_now.returncode == 0 and head_now.stdout.strip() != pre_sha:
            clear_hidden_index_flags(repo)
            det_rec = run_git(repo, ["checkout", "--detach", "-f", pre_sha])
            if det_rec.returncode != 0:
                raise RuntimeError(
                    f"failed to detach from drifted branch `{cur_ref}` during rollback: {det_rec.stderr.strip()}"
                )

    clear_hidden_index_flags(repo)
    removed_squash = remove_squash_msg(repo)

    reset_proc = None
    for attempt in range(3):
        reset_proc = run_git(repo, ["reset", "--hard", pre_sha])
        if reset_proc.returncode == 0:
            break
        if attempt < 2:
            time.sleep(0.3)
    assert reset_proc is not None
    if reset_proc.returncode != 0:
        raise RuntimeError(
            f"git reset --hard {pre_sha[:12]} failed: {reset_proc.stderr.strip()}. "
            "Next: check for lingering processes locking worktree files and retry."
        )

    removed_squash = remove_squash_msg(repo) or removed_squash
    clean_proc = None
    for attempt in range(3):
        clean_proc = run_git(repo, ["clean", "-ffd", "-e", "/.work/"])
        if clean_proc.returncode == 0:
            break
        if attempt < 2:
            time.sleep(0.3)
    assert clean_proc is not None
    if clean_proc.returncode != 0:
        raise RuntimeError(f"git clean -ffd -e /.work/ failed: {clean_proc.stderr.strip()}")

    if reattach_ref and not current_branch_ref(repo):
        reattach_branch_if_needed(
            repo,
            reattach_ref[len("refs/heads/") :],
            orig_branch_ref=reattach_ref,
            restore_sha=pre_sha,
        )
        head_after = run_git(repo, ["rev-parse", "HEAD"])
        if head_after.returncode == 0 and head_after.stdout.strip() != pre_sha:
            if not preserve_concurrent_branch:
                rst2 = run_git(repo, ["reset", "--hard", pre_sha])
                if rst2.returncode != 0:
                    raise RuntimeError(
                        f"git reset --hard {pre_sha[:12]} failed after re-attaching `{reattach_ref}`: "
                        f"{rst2.stderr.strip()}"
                    )

    dirty = get_dirty_paths(repo, ignore_work_dir=True)
    if dirty:
        raise RuntimeError(
            f"worktree still dirty after rollback ({len(dirty)} item(s), e.g. {dirty[0]}). "
            "Next: inspect locked/permission-denied files manually."
        )

    for inflight_p, _ in inflight_marker_paths(repo):
        inflight_p.unlink(missing_ok=True)
    should_prune = (not has_preflight_only) if prune_pending_refs is None else bool(prune_pending_refs)
    if should_prune:
        prune_pending_red_refs_for_pre_wave(repo, pre_sha)

    result: dict = {
        "action": "rollback-wave",
        "status": "ROLLED_BACK",
        "pre_wave": pre_sha[:12],
        "squash_msg_removed": removed_squash,
        "worktree_clean": True,
    }

    if rerun_cmd:
        rc, out, timed_out, _spawn_failed = run_shell_command(repo, rerun_cmd, timeout_sec)
        log_path = write_log(repo, "pre-wave-rerun", f"$ {rerun_cmd}\n\n{out}")
        result["pre_wave_check"] = {
            "command": rerun_cmd,
            "exit_code": rc,
            "timed_out": timed_out,
            "result": "PASS" if rc == 0 else "FAIL",
            "log_path": str(log_path),
            "tail": tail_lines(out, 10),
        }
    return result
