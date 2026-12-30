"""Cross-OS safe worktree salvage for 240K child hard-yield (stdlib + git CLI).

Works identically whether `.work/` is listed in `.gitignore` or not:
- Resolves repo root (immune to subdir CWD drift) and rejects `.work/` / untracked symlink/junction escapes.
- Blocks tracked `.work/` in `HEAD`, hidden index flags, embedded repos, and `[red_lock]` edits
  (case-insensitive on Windows) BEFORE mutating disk or index.
- Exits `CLEAN` (0) without overwriting prior patches when no non-`.work/` edits exist.
- Unstages `.work/` safely before reset, builds binary diff(s) via a backdated temporary `GIT_INDEX_FILE`
  (preserving diverged staged edits in `salvage.index.patch` if present), stages patches outside the
  worktree during `git reset --hard HEAD`, removes ONLY non-`HEAD` captured untracked files (handling
  Windows read-only files), rotates prior non-empty `salvage.patch` to `salvage.prev.patch`, and
  verifies `git apply --check` round-trips cleanly against `HEAD`.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

from locked_tests import collect_locked_files, get_hidden_index_flags

from .git_core import EMPTY_TREE_SHA, _clean_git_env, norm_repo_path, run_git
from .plan_locks import resolve_plan_locks

_TRACK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_WIN_RESERVED_STEMS = frozenset(
    {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
)
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


def _cmp_key(path_str: str) -> str:
    return path_str.lower() if os.name == "nt" else path_str


def _is_reparse_or_symlink(p: Path) -> bool:
    if p.is_symlink():
        return True
    if hasattr(p, "is_junction"):
        try:
            if p.is_junction():
                return True
        except OSError:
            pass
    if os.name == "nt":
        try:
            st = os.lstat(p)
            if getattr(st, "st_file_attributes", 0) & _REPARSE_ATTR:
                return True
        except OSError:
            pass
    return False


def _validate_track_id(track_id: str) -> str:
    val = track_id.strip()
    if not val or not _TRACK_ID_RE.fullmatch(val) or ".." in val:
        raise RuntimeError(
            f"invalid --track '{track_id}' (must match [A-Za-z0-9][A-Za-z0-9._-]{{0,127}}, no '..'). "
            "Next: pass the concrete track ID slug (do not leave '<track_id>' literal)."
        )
    if val.split(".", 1)[0].lower() in _WIN_RESERVED_STEMS or val.endswith("."):
        raise RuntimeError(
            f"invalid --track '{track_id}' (reserved OS filename). "
            "Next: pass a normal track slug like auth_20261230."
        )
    return val


def _is_work_path(rel: str) -> bool:
    norm = norm_repo_path(rel)
    return norm == ".work" or norm.startswith(".work/")


def _run_git_raw(
    repo: Path,
    args: list[str],
    *,
    env_extra: dict[str, str] | None = None,
    input_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    env = _clean_git_env()
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "-c",
            "core.longpaths=true",
            "-c",
            "diff.suppressBlankEmpty=false",
            "-C",
            str(repo),
            *args,
        ],
        input=input_bytes,
        capture_output=True,
        env=env,
        timeout=30,
        check=False,
    )


def _split_nul(raw: str) -> list[str]:
    return [tok for tok in raw.split("\0") if tok]


def _collect_tracked_changes(repo: Path) -> tuple[set[str], list[str]]:
    changed: set[str] = set()
    staged_work: set[str] = set()
    for diff_args in (
        ["diff", "--name-only", "--no-renames", "-z", "HEAD"],
        ["diff", "--cached", "--name-only", "--no-renames", "-z", "HEAD"],
    ):
        proc = run_git(repo, diff_args)
        if proc.returncode != 0:
            raise RuntimeError(f"git {' '.join(diff_args[:2])} failed: {proc.stderr.strip()}")
        for tok in _split_nul(proc.stdout):
            norm = norm_repo_path(tok)
            if not norm:
                continue
            if _is_work_path(norm):
                staged_work.add(norm)
            else:
                changed.add(norm)
    return changed, sorted(staged_work)


def _collect_untracked_files(repo: Path) -> tuple[list[str], list[str]]:
    proc = run_git(repo, ["ls-files", "-z", "--others", "--exclude-standard"])
    if proc.returncode != 0:
        raise RuntimeError(f"git ls-files --others failed: {proc.stderr.strip()}")
    files: list[str] = []
    embedded_repos: list[str] = []
    for tok in _split_nul(proc.stdout):
        norm = norm_repo_path(tok)
        if not norm or _is_work_path(norm):
            continue
        trimmed = norm.rstrip("/")
        if norm.endswith("/") or (repo / trimmed / ".git").exists():
            embedded_repos.append(trimmed)
            continue
        files.append(norm)
    return sorted(set(files)), sorted(set(embedded_repos))


def _check_work_dir_safety(repo_res: Path, safe_track: str) -> str | None:
    work_dir = repo_res / ".work"
    if work_dir.exists() or work_dir.is_symlink():
        if _is_reparse_or_symlink(work_dir) or not work_dir.is_dir():
            return "`.work` is a symlink/junction or non-directory (refusing to write outside repo)"
        if work_dir.resolve() != work_dir:
            return "`.work` resolves outside repository root (refusing to write outside repo)"
    track_dir = work_dir / safe_track
    if track_dir.exists() or track_dir.is_symlink():
        if _is_reparse_or_symlink(track_dir) or not track_dir.is_dir():
            return f"`.work/{safe_track}` is a symlink/junction or non-directory"
        if track_dir.resolve() != track_dir:
            return f"`.work/{safe_track}` resolves outside `.work/`"
    return None


def _find_junction_or_symlink_escape(repo_res: Path, rel_paths: set[str] | list[str]) -> str | None:
    work_res = repo_res / ".work"
    for rel in sorted(set(rel_paths)):
        parts = Path(rel).parts
        cur = repo_res
        for idx, part in enumerate(parts):
            cur = cur / part
            is_leaf = idx == len(parts) - 1
            if not is_leaf:
                if _is_reparse_or_symlink(cur):
                    return f"path `{rel}` traverses directory symlink/junction `{cur.relative_to(repo_res).as_posix()}`"
                if cur.exists():
                    try:
                        resolved = cur.resolve()
                    except OSError:
                        return f"path `{rel}` has unresolvable ancestor"
                    if not resolved.is_relative_to(repo_res) or resolved == work_res or resolved.is_relative_to(work_res):
                        return f"path `{rel}` resolves outside worktree or into `.work/`"
            elif cur.exists() or cur.is_symlink():
                if _is_reparse_or_symlink(cur):
                    if cur.is_dir():
                        return f"entry `{rel}` is a directory symlink/junction"
                    try:
                        resolved = cur.resolve()
                    except OSError:
                        return f"symlink `{rel}` target cannot be resolved safely"
                    if not resolved.is_relative_to(repo_res) or resolved == work_res or resolved.is_relative_to(work_res):
                        return f"symlink `{rel}` points outside worktree or into `.work/`"
    return None


def _unlink_safe(p: Path) -> None:
    try:
        p.unlink(missing_ok=True)
    except PermissionError:
        if not _is_reparse_or_symlink(p):
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            p.unlink(missing_ok=True)
        else:
            raise


def _prune_empty_parents(repo_res: Path, rel_files: list[str]) -> None:
    work_res = repo_res / ".work"
    for rel in rel_files:
        cur = (repo_res / rel).parent
        while cur != repo_res and cur.is_relative_to(repo_res):
            if cur == work_res or cur.is_relative_to(work_res) or _is_reparse_or_symlink(cur):
                break
            try:
                cur.rmdir()
            except OSError:
                break
            cur = cur.parent


def _ensure_writable_regular_target(p: Path) -> None:
    if not (p.exists() or p.is_symlink()):
        return
    if _is_reparse_or_symlink(p) or p.is_dir():
        raise RuntimeError(f"refusing to overwrite non-regular patch path `{p.name}`")
    try:
        os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass


def _atomic_place_file(src: Path, dst: Path, *, rotate_to: Path | None = None) -> bool:
    dst.parent.mkdir(parents=True, exist_ok=True)
    _ensure_writable_regular_target(dst)
    if rotate_to is not None:
        _ensure_writable_regular_target(rotate_to)
    tmp_dst = dst.parent / f".{dst.name}.{os.getpid()}.tmp"
    rotated = False
    try:
        shutil.copy2(src, tmp_dst)
        if tmp_dst.stat().st_size != src.stat().st_size or tmp_dst.stat().st_size <= 0:
            raise RuntimeError(f"patch size mismatch placing `{dst.name}`")
        if rotate_to is not None and dst.is_file() and dst.stat().st_size > 0:
            os.replace(dst, rotate_to)
            rotated = True
        os.replace(tmp_dst, dst)
        return rotated
    except Exception:
        tmp_dst.unlink(missing_ok=True)
        raise


def salvage_worktree(
    repo: Path,
    *,
    track_id: str,
    locked_from: list[str] | None = None,
    locks_from_plan: list[str] | None = None,
) -> tuple[int, dict]:
    safe_track = _validate_track_id(track_id)
    repo_res = repo.resolve()
    head_proc = run_git(repo_res, ["rev-parse", "--verify", "HEAD^{commit}"])
    if head_proc.returncode != 0:
        raise RuntimeError("HEAD is unborn or invalid. Next: create an initial commit first.")
    head_sha = head_proc.stdout.strip()

    work_err = _check_work_dir_safety(repo_res, safe_track)
    if work_err:
        return 2, {"action": "salvage", "status": "BLOCKED", "base_head": head_sha[:7], "reason": work_err}

    head_work = run_git(repo_res, ["ls-tree", "-r", "--name-only", "-z", "HEAD", "--", ".work"])
    if head_work.returncode == 0 and _split_nul(head_work.stdout):
        return 2, {
            "action": "salvage",
            "status": "BLOCKED",
            "base_head": head_sha[:7],
            "reason": "`.work/` contains files tracked in HEAD; untrack `.work/` before salvaging",
        }

    hidden_flags = get_hidden_index_flags(repo_res, run_git)
    if hidden_flags:
        return 2, {
            "action": "salvage",
            "status": "BLOCKED",
            "base_head": head_sha[:7],
            "reason": (
                f"hidden git index flag detected ({hidden_flags[0][0]} on `{hidden_flags[0][1]}`); "
                "clear index flags before salvaging"
            ),
        }

    head_tree_proc = run_git(repo_res, ["ls-tree", "-r", "--name-only", "-z", "HEAD"])
    if head_tree_proc.returncode != 0:
        raise RuntimeError(f"git ls-tree HEAD failed: {head_tree_proc.stderr.strip()}")
    head_file_keys = {_cmp_key(norm_repo_path(p)) for p in _split_nul(head_tree_proc.stdout) if p}

    tracked_changed, staged_work_paths = _collect_tracked_changes(repo_res)
    raw_untracked, embedded_repos = _collect_untracked_files(repo_res)
    if embedded_repos:
        return 2, {
            "action": "salvage",
            "status": "BLOCKED",
            "base_head": head_sha[:7],
            "reason": (
                f"embedded git repository detected outside .work/: `{embedded_repos[0]}`; "
                "move or remove before salvaging (refusing to stage gitlink or delete)"
            ),
        }

    # Separate HEAD-tracked files removed via `git rm --cached` from true untracked files.
    untracked_to_unlink: list[str] = []
    add_n_candidates: set[str] = set()
    for rel in raw_untracked:
        add_n_candidates.add(rel)
        if _cmp_key(rel) in head_file_keys:
            tracked_changed.add(rel)
        else:
            untracked_to_unlink.append(rel)

    # Include `.gitignore`-matched `git rm --cached` files that still exist on disk so live edits are captured.
    cached_del = run_git(repo_res, ["diff", "--cached", "--diff-filter=D", "--name-only", "--no-renames", "-z", "HEAD"])
    if cached_del.returncode == 0:
        for tok in _split_nul(cached_del.stdout):
            norm = norm_repo_path(tok)
            if norm and not _is_work_path(norm) and ((repo_res / norm).exists() or (repo_res / norm).is_symlink()):
                tracked_changed.add(norm)
                add_n_candidates.add(norm)

    junc_err = _find_junction_or_symlink_escape(repo_res, tracked_changed | set(untracked_to_unlink) | add_n_candidates)
    if junc_err:
        return 2, {"action": "salvage", "status": "BLOCKED", "base_head": head_sha[:7], "reason": junc_err}

    if not tracked_changed and not untracked_to_unlink:
        return 0, {
            "action": "salvage",
            "status": "CLEAN",
            "base_head": head_sha[:7],
            "reason": "working tree has no non-.work uncommitted changes (existing patches preserved)",
        }

    all_lock_refs = [r for r in (locked_from or []) if r and r.strip()]
    plan_flags: list[dict] = []
    if locks_from_plan:
        _, plan_shas, plan_flags = resolve_plan_locks(
            repo_res, EMPTY_TREE_SHA, head_sha, True, locks_from_plan
        )
        for sha in plan_shas:
            if sha not in all_lock_refs:
                all_lock_refs.append(sha)
    if plan_flags:
        return 2, {
            "action": "salvage",
            "status": "BLOCKED",
            "base_head": head_sha[:7],
            "reason": "plan [red_lock] audit flagged malformed or removed lock anchors",
            "red_flags": plan_flags,
        }

    locked_files = collect_locked_files(repo_res, all_lock_refs, run_git) if all_lock_refs else set()
    all_touched = tracked_changed | set(untracked_to_unlink)
    locked_keys = {_cmp_key(p) for p in locked_files}
    locked_touched = sorted(p for p in all_touched if _cmp_key(p) in locked_keys)
    if locked_touched:
        return 2, {
            "action": "salvage",
            "status": "BLOCKED",
            "base_head": head_sha[:7],
            "reason": (
                f"uncommitted edits touch [red_lock] file(s): {', '.join(locked_touched[:5])}; "
                "restore locked test file(s) (`git checkout HEAD -- <file>`) before salvaging"
            ),
            "locked_files": locked_touched,
        }

    idx_proc = run_git(repo_res, ["rev-parse", "--git-path", "index"])
    if idx_proc.returncode != 0 or not idx_proc.stdout.strip():
        raise RuntimeError(f"failed to resolve git index path: {idx_proc.stderr.strip()}")
    raw_idx = Path(idx_proc.stdout.strip())
    real_index = raw_idx if raw_idx.is_absolute() else (repo_res / raw_idx)

    with tempfile.TemporaryDirectory(prefix="kratos_salvage_") as td:
        td_path = Path(td)
        tmp_index = td_path / "index"
        if real_index.is_file():
            shutil.copy2(real_index, tmp_index)
            os.utime(tmp_index, (86400, 86400))
        idx_env = {"GIT_INDEX_FILE": str(tmp_index)}

        if staged_work_paths:
            _run_git_raw(repo_res, ["reset", "-q", "HEAD", "--", ".work"], env_extra=idx_env)

        staged_diff_proc = _run_git_raw(repo_res, ["diff", "--cached", "--binary", "--no-ext-diff", "HEAD"], env_extra=idx_env)
        if staged_diff_proc.returncode != 0:
            raise RuntimeError(f"git diff --cached failed: {staged_diff_proc.stderr.decode('utf-8', 'replace').strip()}")
        staged_diff_bytes = staged_diff_proc.stdout

        staged_names_proc = _run_git_raw(repo_res, ["diff", "--cached", "--name-only", "--no-renames", "-z", "HEAD"], env_extra=idx_env)
        wt_vs_idx_proc = _run_git_raw(repo_res, ["diff", "--name-only", "--no-renames", "-z"], env_extra=idx_env)
        staged_names = {norm_repo_path(p) for p in _split_nul(staged_names_proc.stdout.decode("utf-8", "replace")) if p and not _is_work_path(p)}
        wt_vs_idx_names = {norm_repo_path(p) for p in _split_nul(wt_vs_idx_proc.stdout.decode("utf-8", "replace")) if p and not _is_work_path(p)}

        if add_n_candidates:
            payload = b"\0".join(p.encode("utf-8") for p in sorted(add_n_candidates)) + b"\0"
            add_proc = _run_git_raw(
                repo_res,
                ["add", "-f", "-N", "--pathspec-from-file=-", "--pathspec-file-nul"],
                env_extra=idx_env,
                input_bytes=payload,
            )
            if add_proc.returncode != 0:
                raise RuntimeError(f"git add -f -N on temporary index failed: {add_proc.stderr.decode('utf-8', 'replace').strip()}")

        diff_proc = _run_git_raw(repo_res, ["diff", "--binary", "--no-ext-diff", "HEAD"], env_extra=idx_env)
        if diff_proc.returncode != 0:
            raise RuntimeError(f"git diff --binary HEAD failed: {diff_proc.stderr.decode('utf-8', 'replace').strip()}")
        wt_diff_bytes = diff_proc.stdout

        index_extra_bytes = b""
        if wt_diff_bytes:
            primary_bytes = wt_diff_bytes
            if staged_diff_bytes and (staged_names & (wt_vs_idx_names | add_n_candidates)):
                index_extra_bytes = staged_diff_bytes
        elif staged_diff_bytes:
            primary_bytes = staged_diff_bytes
        else:
            raise RuntimeError("git diff produced 0 bytes despite detected changes; refusing to reset worktree")

        staged_primary = td_path / "salvage.patch"
        staged_primary.write_bytes(primary_bytes)
        if staged_primary.stat().st_size != len(primary_bytes):
            raise RuntimeError("salvage patch size mismatch in staging dir; refusing to reset worktree")
        staged_index_file: Path | None = None
        if index_extra_bytes:
            staged_index_file = td_path / "salvage.index.patch"
            staged_index_file.write_bytes(index_extra_bytes)

        # Unstage `.work/` and atomically place patches BEFORE `git reset --hard HEAD` so placement
        # failures can never wipe uncommitted worktree edits (`.work/` is already verified untracked in HEAD).
        if staged_work_paths:
            unstage = run_git(repo_res, ["reset", "-q", "HEAD", "--", ".work"])
            if unstage.returncode != 0:
                raise RuntimeError(f"failed to unstage `.work/` before reset: {unstage.stderr.strip()}")

        track_dir = repo_res / ".work" / safe_track
        patch_path = track_dir / "salvage.patch"
        prev_patch_path = track_dir / "salvage.prev.patch"
        prev_rotated = _atomic_place_file(staged_primary, patch_path, rotate_to=prev_patch_path)
        rel_index_patch: str | None = None
        if staged_index_file is not None:
            idx_patch_path = track_dir / "salvage.index.patch"
            _atomic_place_file(staged_index_file, idx_patch_path)
            rel_index_patch = idx_patch_path.relative_to(repo_res).as_posix()

        rst = run_git(repo_res, ["reset", "--hard", "HEAD"])
        if rst.returncode != 0:
            raise RuntimeError(f"`git reset --hard HEAD` failed: {rst.stderr.strip()}")
        for rel in untracked_to_unlink:
            p = repo_res / rel
            if p.exists() or p.is_symlink():
                _unlink_safe(p)
        _prune_empty_parents(repo_res, untracked_to_unlink)

    rel_patch = patch_path.relative_to(repo_res).as_posix()
    chk = run_git(repo_res, ["apply", "--check", rel_patch])
    res: dict = {
        "action": "salvage",
        "status": "SALVAGED",
        "base_head": head_sha[:7],
        "base_head_full": head_sha,
        "patch_path": rel_patch,
        "patch_bytes": len(primary_bytes),
        "files_count": len(all_touched),
        "files": sorted(all_touched)[:12],
        "apply_check_ok": chk.returncode == 0,
        "next": (
            f"Cold retry may restore via `git apply --check {rel_patch} && git apply {rel_patch}` "
            "and delete the patch after a clean commit."
        ),
    }
    if prev_rotated:
        res["prev_patch_path"] = prev_patch_path.relative_to(repo_res).as_posix()
    if rel_index_patch:
        res["index_patch_path"] = rel_index_patch
    if chk.returncode != 0:
        res["reason"] = f"warning: git apply --check returned {chk.returncode}: {chk.stderr.strip()[:160]}"
    return 0, res
