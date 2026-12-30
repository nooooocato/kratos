#!/usr/bin/env python3
"""Junction/symlink-safe state persistence, swarm sentinels, and `.work/` hazard probes.

Pure stdlib (`python -B -S` safe). Private helper module loaded by `hooks/_odometer.py`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile

_MAX_SWARM_TRACKED = 64
_MAX_INTEGRATOR_DIR_SCAN = 4096
_MAX_INTEGRATOR_STATS = 64
_MAX_WORK_DIR_SCAN = 1024
_MAX_WORK_TRACK_DIRS = 256
_SKIP_WORK_SUBDIRS = frozenset({"integrator", "spikes", "drafts", "tools"})
_INTEGRATOR_SENTINELS = ("wave-inflight.json", "red-inflight.json", "preflight-inflight.json")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,128}$")
_SWARM_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
_RESERVED_SWARM_NAMES = frozenset({"all", "coordinator"})
_VALID_ROLES = frozenset({"root", "child", "child_t1"})


def _is_reparse(st: os.stat_result) -> bool:
    return bool(getattr(st, "st_reparse_tag", 0))


def is_regular_nonlink(path: str) -> bool:
    try:
        st = os.lstat(path)
        return stat.S_ISREG(st.st_mode) and not _is_reparse(st)
    except OSError:
        return False


def is_real_dir(path: str) -> bool:
    try:
        st = os.lstat(path)
        return stat.S_ISDIR(st.st_mode) and not _is_reparse(st)
    except OSError:
        return False


def _entry_is_regular_nonlink(entry: os.DirEntry[str]) -> bool:
    try:
        if not entry.is_file(follow_symlinks=False):
            return False
        return not _is_reparse(entry.stat(follow_symlinks=False))
    except OSError:
        return False


def _entry_is_real_dir(entry: os.DirEntry[str]) -> bool:
    try:
        if not entry.is_dir(follow_symlinks=False):
            return False
        return not _is_reparse(entry.stat(follow_symlinks=False))
    except OSError:
        return False


def session_state_key(payload: dict) -> str:
    raw_cid = str(payload.get("conversationId") or "").strip()
    if raw_cid:
        return raw_cid
    tp = payload.get("transcriptPath")
    if isinstance(tp, str) and tp.strip():
        return f"tp:{os.path.normcase(os.path.abspath(tp.strip()))}"
    return ""


def state_file_path(payload: dict, state_key: str) -> str:
    digest = hashlib.sha256(state_key.encode("utf-8", "replace")).hexdigest()[:16]
    art_dir = payload.get("artifactDirectoryPath")
    if isinstance(art_dir, str) and art_dir.strip():
        return os.path.join(art_dir.strip(), "scratch", f".kratos_odometer_{digest}.json")
    return os.path.join(tempfile.gettempdir(), f"kratos-odometer-{digest}.json")


def swarm_dir_path(payload: dict, state_key: str) -> str:
    digest = hashlib.sha256(state_key.encode("utf-8", "replace")).hexdigest()[:16]
    art_dir = payload.get("artifactDirectoryPath")
    if isinstance(art_dir, str) and art_dir.strip():
        return os.path.join(art_dir.strip(), "scratch", f".kratos_swarm_{digest}")
    return os.path.join(tempfile.gettempdir(), f"kratos-swarm-{digest}")


_MAX_STATE_FILE_BYTES = 65536


def _valid_parent_dir(parent: str, *, allow_missing: bool = False) -> bool:
    if not parent:
        return True
    if os.path.basename(parent) == "scratch":
        art_dir = os.path.dirname(parent)
        if art_dir and (os.path.lexists(art_dir) or not allow_missing) and not is_real_dir(art_dir):
            return False
    if os.path.lexists(parent):
        return is_real_dir(parent)
    return allow_missing


def load_state(state_path: str) -> tuple[set[int], int, str, str, bool]:
    """Return `(fired, last_critical_k, checkpoint_id, role, has_cp_epoch)`."""
    try:
        parent = os.path.dirname(state_path)
        if parent and not _valid_parent_dir(parent):
            return set(), 0, "", "", False
        st = os.lstat(state_path)
        if not stat.S_ISREG(st.st_mode) or _is_reparse(st) or st.st_size > _MAX_STATE_FILE_BYTES:
            return set(), 0, "", "", False
        fd = os.open(state_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return set(), 0, "", "", False
    if not isinstance(data, dict):
        return set(), 0, "", "", False
    raw = data.get("fired")
    fired = {x for x in raw if isinstance(x, int) and not isinstance(x, bool)} if isinstance(raw, list) else set()
    raw_crit = data.get("last_critical_k")
    last_crit = raw_crit if isinstance(raw_crit, int) and not isinstance(raw_crit, bool) and raw_crit > 0 else 0
    raw_cp_id = data.get("checkpoint_id")
    if isinstance(raw_cp_id, str) and raw_cp_id.strip():
        cp_id = raw_cp_id.strip()
    else:
        raw_cp = data.get("checkpoint_offset")
        cp_id = str(raw_cp) if isinstance(raw_cp, int) and not isinstance(raw_cp, bool) and raw_cp > 0 else ""
    raw_role = data.get("role")
    role = raw_role.strip() if isinstance(raw_role, str) and raw_role.strip() in _VALID_ROLES else ""
    has_cp_epoch = "checkpoint_id" in data or "checkpoint_offset" in data or bool(role)
    return fired, last_crit, cp_id, role, has_cp_epoch


def save_state(
    state_path: str,
    fired: set[int],
    last_critical_k: int,
    checkpoint_id: str,
    role: str,
) -> bool:
    tmp_path = f"{state_path}.{os.getpid()}.tmp"
    created_tmp = False
    try:
        parent = os.path.dirname(state_path)
        if parent:
            if not _valid_parent_dir(parent, allow_missing=True):
                return False
            os.makedirs(parent, exist_ok=True)
            if not _valid_parent_dir(parent):
                return False
        if os.path.lexists(state_path) and not is_regular_nonlink(state_path):
            return False
        if os.path.lexists(tmp_path):
            if not is_regular_nonlink(tmp_path):
                return False
            os.unlink(tmp_path)
        payload: dict[str, object] = {
            "fired": sorted(fired),
            "last_critical_k": max(0, int(last_critical_k)),
            "checkpoint_id": str(checkpoint_id or ""),
            "role": role,
        }
        open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(tmp_path, open_flags, 0o600)
        created_tmp = True
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, separators=(",", ":"))
        os.replace(tmp_path, state_path)
        return True
    except OSError:
        if created_tmp:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        return False


def update_swarm_workers(payload: dict, action: str, args: dict) -> None:
    """Lock-free, junction/symlink-safe per-worker sentinel tracking for `/swarm`."""
    state_key = session_state_key(payload)
    if not state_key:
        return
    base_name = str(args.get("name") or "").strip().lower()
    if not base_name:
        return
    sdir = swarm_dir_path(payload, state_key)
    parent = os.path.dirname(sdir)

    if action == "add":
        if (
            not _SWARM_NAME_RE.fullmatch(base_name)
            or base_name in _RESERVED_SWARM_NAMES
            or base_name.startswith("coordinator-")
        ):
            return
        tasks = args.get("tasks")
        raw_n = args.get("n")
        if isinstance(tasks, list) and len(tasks) > 0:
            count = min(len(tasks), _MAX_SWARM_TRACKED)
            names = [f"{base_name}-{i}" for i in range(1, count + 1)]
        elif isinstance(raw_n, int) and not isinstance(raw_n, bool) and raw_n > 1:
            count = min(raw_n, _MAX_SWARM_TRACKED)
            names = [f"{base_name}-{i}" for i in range(1, count + 1)]
        else:
            names = [base_name]
        valid_names = [nm for nm in names if _SWARM_NAME_RE.fullmatch(nm)]
        if not valid_names:
            return
        try:
            if parent and not _valid_parent_dir(parent, allow_missing=True):
                return
            if os.path.lexists(sdir) and not is_real_dir(sdir):
                return
            os.makedirs(sdir, exist_ok=True)
            if (parent and not _valid_parent_dir(parent)) or not is_real_dir(sdir):
                return
            open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            for nm in valid_names:
                marker = os.path.join(sdir, nm)
                if os.path.lexists(marker):
                    continue
                try:
                    fd = os.open(marker, open_flags, 0o600)
                    os.close(fd)
                except OSError:
                    continue
        except OSError:
            pass
    elif action == "kill":
        if (parent and not _valid_parent_dir(parent)) or not is_real_dir(sdir):
            return
        if base_name == "all":
            try:
                with os.scandir(sdir) as it:
                    for idx, entry in enumerate(it):
                        if idx >= _MAX_SWARM_TRACKED * 2:
                            break
                        if _SWARM_NAME_RE.fullmatch(entry.name) and _entry_is_regular_nonlink(entry):
                            try:
                                os.unlink(entry.path)
                            except OSError:
                                continue
            except OSError:
                pass
            return
        if not _SWARM_NAME_RE.fullmatch(base_name):
            return
        shard_re = re.compile(rf"^{re.escape(base_name)}-\d+$")
        try:
            exact = os.path.join(sdir, base_name)
            if is_regular_nonlink(exact):
                try:
                    os.unlink(exact)
                except OSError:
                    pass
            with os.scandir(sdir) as it:
                for idx, entry in enumerate(it):
                    if idx >= _MAX_SWARM_TRACKED * 2:
                        break
                    if shard_re.fullmatch(entry.name) and _entry_is_regular_nonlink(entry):
                        try:
                            os.unlink(entry.path)
                        except OSError:
                            continue
        except OSError:
            pass


def list_active_swarm_workers(payload: dict, state_key: str) -> list[str]:
    sdir = swarm_dir_path(payload, state_key)
    parent = os.path.dirname(sdir)
    if (parent and not _valid_parent_dir(parent)) or not is_real_dir(sdir):
        return []
    workers: list[str] = []
    try:
        with os.scandir(sdir) as it:
            for idx, entry in enumerate(it):
                if idx >= _MAX_SWARM_TRACKED * 2:
                    break
                name = entry.name
                if _SWARM_NAME_RE.fullmatch(name) and _entry_is_regular_nonlink(entry):
                    workers.append(name)
    except OSError:
        return []
    workers.sort()
    return workers[:6]


def probe_work_hazards(ws_root: str | None) -> tuple[bool, list[str], list[str]]:
    """Junction/symlink-safe zero-subprocess `.work/` probe returning `(has_digest, salvage, integrator)`."""
    if not ws_root:
        return False, [], []
    work_dir = os.path.join(ws_root, ".work")
    if not is_real_dir(work_dir):
        return False, [], []

    has_digest = is_regular_nonlink(os.path.join(work_dir, "morning-digest.md"))
    salvage_items: list[str] = []
    integrator_items: list[str] = []

    integ_dir = os.path.join(work_dir, "integrator")
    if is_real_dir(integ_dir):
        for sentinel in _INTEGRATOR_SENTINELS:
            if is_regular_nonlink(os.path.join(integ_dir, sentinel)):
                integrator_items.append(sentinel)
        try:
            stat_count = 0
            with os.scandir(integ_dir) as it:
                for idx, entry in enumerate(it):
                    if idx >= _MAX_INTEGRATOR_DIR_SCAN or stat_count >= _MAX_INTEGRATOR_STATS:
                        break
                    name = entry.name
                    if not (name.startswith("red-token-") and name.endswith(".json")):
                        continue
                    stat_count += 1
                    if not _entry_is_regular_nonlink(entry):
                        continue
                    integrator_items.append(name if _SAFE_NAME_RE.fullmatch(name) else "<unsafe-name>")
        except OSError:
            pass
    integrator_items.sort()

    try:
        checked_dirs = 0
        with os.scandir(work_dir) as it:
            for idx, entry in enumerate(it):
                if idx >= _MAX_WORK_DIR_SCAN or checked_dirs >= _MAX_WORK_TRACK_DIRS:
                    break
                name = entry.name
                if name in _SKIP_WORK_SUBDIRS or not _entry_is_real_dir(entry):
                    continue
                checked_dirs += 1
                if not is_regular_nonlink(os.path.join(entry.path, "salvage.patch")):
                    continue
                safe_dir = name if _SAFE_NAME_RE.fullmatch(name) else "<unsafe-track-dir>"
                extras: list[str] = []
                if is_regular_nonlink(os.path.join(entry.path, "salvage.index.patch")):
                    extras.append("+salvage.index.patch")
                if is_regular_nonlink(os.path.join(entry.path, "salvage.prev.patch")):
                    extras.append("+salvage.prev.patch -> verify 2-round BLOCKED limit")
                suffix = f" ({'; '.join(extras)})" if extras else ""
                salvage_items.append(f".work/{safe_dir}/salvage.patch{suffix}")
    except OSError:
        pass
    salvage_items.sort()

    return has_digest, salvage_items[:6], integrator_items[:6]
