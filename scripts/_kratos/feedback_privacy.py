"""Deterministic privacy scanner & workspace-secret collector for Kratos feedback."""

from __future__ import annotations

import getpass
import ipaddress
import os
from pathlib import Path
import re
import socket
import urllib.parse

from .git_core import run_git

_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

_EXEMPT_GENERIC_NAMES: frozenset[str] = frozenset(
    {
        "kratos",
        "main",
        "master",
        "head",
        "develop",
        "dev",
        "test",
        "tests",
        "tmp",
        "temp",
        "work",
        "src",
        "app",
        "repo",
        "root",
        "admin",
        "user",
        "users",
        "home",
        "ubuntu",
        "runner",
        "default",
        "workspace",
        "workspaces",
        "project",
        "plugins",
        "config",
        "feedback",
        "github",
        "track",
        "tracks",
        "branch",
        "module",
        "file",
        "files",
        "review",
        "fix",
        "setup",
        "spike",
        "spikes",
        "council",
        "hillclimb",
        "plan",
        "spec",
        "docs",
        "scripts",
        "assets",
        "rules",
        "hooks",
        "archive",
        "decisions",
        "localhost",
        "index",
        "feat",
        "feature",
        "hotfix",
        "bugfix",
        "chore",
        "refactor",
        "release",
        "readme",
        "knowledge",
    }
)

_EXEMPT_PROTOCOL_FILES: frozenset[str] = frozenset(
    {
        "kratos/protocol.md",
        "kratos/product.md",
        "kratos/product-ambitions.md",
        "kratos/journeys.md",
        "kratos/backlog.md",
        "kratos/tracks.md",
        "kratos/tech-stack.md",
        "kratos/archive/index.md",
        "kratos/decisions/active.md",
        "kratos/knowledge/index.md",
        "agents.md",
        "agents.local.md",
        "skill.md",
        "readme.md",
        "rules/kratos_adapter.md",
        "references/agy-models.md",
        "references/overnight-goal.md",
        "references/swarm-scheduler.md",
        "scripts/submit_feedback.py",
        "scripts/drift_radar.py",
        "scripts/verify_scope.py",
        "scripts/kratos_ctl.py",
        "scripts/locked_tests.py",
        "scripts/protocol_gates.py",
        "hooks/kratos_hook.py",
    }
)

_EXEMPT_HASHED_BASENAMES: frozenset[str] = frozenset(
    {
        "protocol.md",
        "product.md",
        "product-ambitions.md",
        "journeys.md",
        "backlog.md",
        "tracks.md",
        "tech-stack.md",
        "index.md",
        "active.md",
        "plan.md",
        "spec.md",
        "skill.md",
        "readme.md",
        "agents.md",
        "agents.local.md",
        "kratos_adapter.md",
        "agy-models.md",
        "overnight-goal.md",
        "swarm-scheduler.md",
        "kratos_hook.py",
        "submit_feedback.py",
        "drift_radar.py",
        "verify_scope.py",
        "kratos_ctl.py",
        "locked_tests.py",
        "protocol_gates.py",
        "feedback_privacy.py",
        "feedback_env.py",
    }
)

_STD_PLACEHOLDER_RE = re.compile(
    r"<(?:repo|track|branch|home|module|file|err|ip|user|host|slug|dir|anchor|tmp|plugin_dir)(?:-(?:[0-9]{1,2}|[A-Za-z]|type))?>",
    re.IGNORECASE,
)
_KRATOS_SKILL_TOKEN_RE = re.compile(
    r"\bkratos-(?:setup|track|spike|work|review|hillclimb|council|feedback|hook|ctl)\b",
    re.IGNORECASE,
)
_SLUG_SUFFIX_DATE_RE = re.compile(r"[_-]\d{8}$")
_SLUG_PREFIX_DATE_RE = re.compile(r"^(?:\d{4}-(?:q[1-4]|\d{2}(?:-\d{2})?)[_-]|(?:rejected|graduated)[_-])", re.IGNORECASE)

_WIN_ABS_PATH_RE = re.compile(r"""(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s"'`<>|]+""")
_UNC_PATH_RE = re.compile(r"""\\\\[A-Za-z0-9_.\-]+\\[^\s"'`<>|]+""")
_POSIX_ABS_PATH_RE = re.compile(
    r"""(?<![A-Za-z0-9_./:-])/(?:Users|home|root|var|etc|opt|mnt|Volumes|private/var|srv|workspace|workspaces|tmp|[A-Za-z]/(?:Users|home))/[^\s"'`<>|]+"""
)
_TILDE_OR_ENV_PATH_RE = re.compile(
    r"""(?:(?<![A-Za-z0-9_./:-])~[\\/][^\s"'`<>|]+|(?:\$\{?(?:HOME|USERPROFILE|WORKSPACE|PWD|TEMP|TMP)\}?|%[A-Za-z_][A-Za-z0-9_]*%)[\\/][^\s"'`<>|]+)"""
)
_SECRET_RE = re.compile(
    r"""(?:gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{20,}|"""
    r"""sk-(?:proj-|ant-)?[A-Za-z0-9_\-]{16,}|sk_(?:live|test)_[A-Za-z0-9]{12,}|"""
    r"""hf_[A-Za-z0-9]{16,}|npm_[A-Za-z0-9]{16,}|pypi-[A-Za-z0-9_\-]{16,}|"""
    r"""AIza[0-9A-Za-z_\-]{20,}|(?:AKIA|ASIA)[0-9A-Z]{16}|"""
    r"""xox[baprs]-[0-9A-Za-z\-]{10,}|glpat-[0-9A-Za-z_\-]{16,}|"""
    r"""eyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}|"""
    r"""-----BEGIN [A-Z ]*PRIVATE KEY-----|"""
    r"""\b(?:Bearer|Basic|Token)\s+[A-Za-z0-9+/=._\-]{16,}|"""
    r"""\b(?:AWS_SECRET_ACCESS_KEY|OPENAI_API_KEY|ANTHROPIC_API_KEY|GITHUB_TOKEN|GH_TOKEN|API_SECRET|PRIVATE_KEY)\s*[:=]\s*["']?[^\s"'`]{8,})"""
)
_EMAIL_RE = re.compile(
    r"""(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}(?![A-Za-z0-9.\-])"""
)
_URI_RE = re.compile(
    r"""(?:[A-Za-z][A-Za-z0-9+.\-]{1,15}://[^\s"'`<>()]+|git@[A-Za-z0-9._\-]+:[^\s"'`<>()]+)""",
    re.IGNORECASE,
)
_IPV4_RE = re.compile(
    r"""(?<![A-Za-z0-9._\-§])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![0-9.])"""
)
_IPV6_CAND_RE = re.compile(r"""(?<![A-Za-z0-9:])([0-9a-fA-F:]{3,39})(?:%[A-Za-z0-9._\-]+)?(?![A-Za-z0-9:])""")
_REL_PATH_CAND_RE = re.compile(
    r"""(?<![A-Za-z0-9_./:\\<])([A-Za-z0-9_.\-]+(?:[/\\][A-Za-z0-9_.\-]+){1,8})(?![A-Za-z0-9_./:\\>])"""
)
_HASHED_FILE_REF_RE = re.compile(
    r"(?<![^\s\"'`<>()\[\]{},，、；;:：#])"
    r"([/\\]{0,2}(?:(?:\.\.|[^\s\"'`<>()\[\]{},，、；;:：#/\\]{1,64})[/\\]){0,8}"
    r"[^\s\"'`<>()\[\]{},，、；;:：#/\\]{1,128}\.[A-Za-z][A-Za-z0-9]{0,9})"
    r"#([0-9a-f]{6,64})(?![A-Za-z0-9_]|-[A-Za-z]{2,})",
    re.IGNORECASE,
)
_FULL_UUID_RE = re.compile(
    r"(?<![0-9a-f])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?![0-9a-f])",
    re.IGNORECASE,
)


def scrub_secret(text: str, *secrets: str | None) -> str:
    out = text
    for sec in secrets:
        if sec and len(sec) >= 6:
            out = out.replace(sec, "<redacted-token>")
    return out


def _redact_snippet(value: str, *, is_secret: bool = False) -> str:
    cleaned = _CTRL_CHARS_RE.sub(" ", value).strip()
    if is_secret:
        prefix = cleaned[:4] if len(cleaned) >= 4 else ""
        return f"{prefix}***"
    if len(cleaned) > 48:
        return cleaned[:20] + "..." + cleaned[-12:]
    return cleaned


def _parse_remote_segments(remote_url: str) -> tuple[str, list[str]]:
    """Return `(host, path_segments)` for HTTPS/SSH git remotes (supports multi-level GitLab groups)."""
    url = remote_url.strip()
    if not url:
        return "", []
    m_scp = re.match(r"^[^@\s]+@([A-Za-z0-9._\-]+):([^\s]+)$", url)
    if m_scp:
        host = m_scp.group(1).lower()
        path = m_scp.group(2).strip("/")
    else:
        parsed = urllib.parse.urlparse(url)
        host = (parsed.hostname or "").lower()
        path = parsed.path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    parts = [p for p in path.split("/") if p]
    return host, parts


def _slug_variants(raw_name: str) -> list[str]:
    stem = raw_name[:-3] if raw_name.lower().endswith(".md") else raw_name
    out = [stem]
    no_suf = _SLUG_SUFFIX_DATE_RE.sub("", stem)
    if no_suf != stem:
        out.append(no_suf)
    for item in list(out):
        no_pre = _SLUG_PREFIX_DATE_RE.sub("", item)
        if no_pre != item:
            out.append(no_pre)
    return out


def collect_workspace_secrets(
    workspace: Path,
    target_repo: str,
) -> tuple[dict[str, set[str]], Path | None, bool]:
    """Collect dynamic sensitive identifiers from workspace/git/OS (exempting target repo).

    Returns `(buckets, scan_base, has_project_context)`.
    """
    target_owner, target_name = target_repo.lower().split("/", 1)
    exempt = set(_EXEMPT_GENERIC_NAMES) | {target_owner, target_name}
    buckets: dict[str, set[str]] = {
        "WORKSPACE_NAME": set(),
        "GIT_REMOTE": set(),
        "GIT_BRANCH": set(),
        "GIT_TAG": set(),
        "KRATOS_SLUG": set(),
        "OS_USER": set(),
    }

    def _add(bucket: str, raw: str, *, min_len: int = 3) -> None:
        val = raw.strip()
        if len(val) < min_len or val.lower() in exempt:
            return
        buckets[bucket].add(val)

    ws = workspace.resolve() if workspace.exists() else workspace
    scan_base: Path | None = None
    has_project_context = False

    if ws.exists() and ws.is_dir():
        _add("WORKSPACE_NAME", ws.name)
        top_res = run_git(ws, ["rev-parse", "--show-toplevel"])
        repo_root = (
            Path(top_res.stdout.strip())
            if (top_res.returncode == 0 and top_res.stdout.strip())
            else None
        )
        if repo_root is not None:
            has_project_context = True
            scan_base = repo_root
            _add("WORKSPACE_NAME", repo_root.name)

            # Capture primary repo dir name when running inside a git worktree.
            comm = run_git(repo_root, ["rev-parse", "--git-common-dir"])
            if comm.returncode == 0 and comm.stdout.strip():
                comm_path = Path(comm.stdout.strip())
                if not comm_path.is_absolute():
                    comm_path = (repo_root / comm_path).resolve()
                else:
                    comm_path = comm_path.resolve()
                if comm_path.name == ".git" and comm_path.parent != comm_path:
                    _add("WORKSPACE_NAME", comm_path.parent.name)

            # Collect all local branches and tags (not just current branch).
            refs = run_git(
                repo_root,
                ["for-each-ref", "--format=%(refname)", "refs/heads", "refs/tags"],
            )
            if refs.returncode == 0:
                for line in refs.stdout.splitlines():
                    ref = line.strip()
                    if ref.startswith("refs/heads/"):
                        bname = ref[len("refs/heads/") :]
                        _add("GIT_BRANCH", bname, min_len=3)
                        if "/" in bname:
                            for seg in bname.split("/"):
                                _add("GIT_BRANCH", seg, min_len=4)
                    elif ref.startswith("refs/tags/"):
                        tname = ref[len("refs/tags/") :]
                        _add("GIT_TAG", tname, min_len=4)

            rem = run_git(repo_root, ["remote", "-v"])
            if rem.returncode == 0:
                for line in rem.stdout.splitlines():
                    parts = line.split()
                    if len(parts) < 2:
                        continue
                    host, segs = _parse_remote_segments(parts[1])
                    if (
                        host == "github.com"
                        and len(segs) >= 2
                        and f"{segs[-2].lower()}/{segs[-1].lower()}" == target_repo.lower()
                    ):
                        continue
                    for seg in segs:
                        _add("GIT_REMOTE", seg, min_len=3)
                    if host and host not in {"github.com", "gitlab.com", "bitbucket.org"}:
                        _add("GIT_REMOTE", host, min_len=4)

            for cfg_key in ("user.name", "user.email"):
                cfg = run_git(repo_root, ["config", "--get", cfg_key])
                if cfg.returncode == 0 and cfg.stdout.strip():
                    val = cfg.stdout.strip()
                    if cfg_key == "user.email" and "@" in val:
                        _add("OS_USER", val.split("@", 1)[0], min_len=4)
                    else:
                        _add("OS_USER", val, min_len=3)
        else:
            scan_base = ws
            if (ws / "kratos").is_dir():
                has_project_context = True

        for sub in (
            "kratos/tracks",
            "kratos/archive",
            "kratos/knowledge",
            ".work/spikes",
            "kratos/.work/spikes",
            "kratos/decisions/archive",
        ):
            sdir = scan_base / sub
            if sdir.is_dir():
                has_project_context = True
                include_md = sub in {"kratos/decisions/archive", "kratos/knowledge"}
                try:
                    for entry in sdir.iterdir():
                        if entry.is_dir() or (include_md and entry.suffix.lower() == ".md"):
                            for var in _slug_variants(entry.name):
                                _add("KRATOS_SLUG", var, min_len=4)
                except OSError:
                    pass

    for cand in (
        os.environ.get("USERNAME", ""),
        os.environ.get("USER", ""),
        os.environ.get("COMPUTERNAME", ""),
        os.environ.get("HOSTNAME", ""),
        Path.home().name,
    ):
        _add("OS_USER", cand, min_len=3)
    for fn in (getpass.getuser, socket.gethostname):
        try:
            _add("OS_USER", fn(), min_len=3)
        except Exception:  # noqa: BLE001
            pass

    return buckets, scan_base, has_project_context


def _is_allowed_target_url(raw_url: str, target_repo: str) -> bool:
    cleaned = raw_url.rstrip(".,;:)]}>")
    if cleaned.lower().startswith(("ssh://", "git@")):
        return False
    parsed = urllib.parse.urlparse(cleaned)
    if (
        parsed.scheme.lower() != "https"
        or (parsed.hostname or "").lower() != "github.com"
        or parsed.port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.params
    ):
        return False
    decoded_path = urllib.parse.unquote(urllib.parse.unquote(parsed.path))
    if "\\" in decoded_path or ".." in decoded_path.split("/"):
        return False
    frag = urllib.parse.unquote(parsed.fragment or "")
    if "://" in frag or "git@" in frag.lower() or "@" in frag:
        return False
    expected_prefix = f"/{target_repo.lower()}"
    norm_path = decoded_path.lower().rstrip("/")
    return norm_path == expected_prefix or norm_path.startswith(expected_prefix + "/")


def _make_term_regex(term: str) -> re.Pattern[str]:
    escaped = re.escape(term)
    if term.isascii():
        return re.compile(rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])", re.IGNORECASE)
    return re.compile(escaped, re.IGNORECASE)


def _mask_safe_protocol_tokens(line: str) -> str:
    masked = _STD_PLACEHOLDER_RE.sub(" ", line)
    return _KRATOS_SKILL_TOKEN_RE.sub(" ", masked)


def _exists_in_workspace(scan_base: Path | None, candidate: str) -> bool:
    if scan_base is None:
        return False
    norm = candidate.replace("\\", "/").lstrip("./")
    if norm.lower() in _EXEMPT_PROTOCOL_FILES:
        return False
    if norm.lower().startswith(("kratos/decisions/active.md", "kratos/knowledge/index.md")):
        return False
    try:
        target = (scan_base / norm).resolve()
        return target.is_relative_to(scan_base.resolve()) and target.exists()
    except OSError:
        return False


def scan_privacy(
    title: str,
    body: str,
    *,
    workspace: Path,
    target_repo: str,
    labels: list[str] | None = None,
    active_token: str | None = None,
    env_node_tag: str | None = None,
) -> tuple[list[dict[str, object]], bool]:
    """Scan title, labels, and body for leaks. Returns `(findings, has_project_context)`."""
    findings: list[dict[str, object]] = []
    seen_keys: set[tuple[str, int, str]] = set()
    dyn_buckets, scan_base, has_project_context = collect_workspace_secrets(workspace, target_repo)
    dyn_patterns = [
        (code, _make_term_regex(term))
        for code, terms in dyn_buckets.items()
        for term in sorted(terms)
    ]

    def _record(section: str, line_no: int, code: str, snippet: str, *, is_secret: bool = False) -> None:
        key = (section, line_no, code)
        if key in seen_keys:
            return
        seen_keys.add(key)
        findings.append(
            {
                "section": section,
                "line": line_no,
                "code": code,
                "snippet": _redact_snippet(snippet, is_secret=is_secret),
            }
        )

    # Catch active_token split across newlines/spaces in body.
    if active_token and len(active_token) >= 6:
        compact_body = re.sub(r"\s+", "", body)
        if active_token in compact_body and active_token not in body:
            _record("body", 1, "ACTIVE_TOKEN_LEAK", "<redacted-feedback-token>", is_secret=True)

    sections: list[tuple[str, list[str]]] = [
        ("title", [title]),
        ("label", list(labels or [])),
        ("body", body.splitlines()),
    ]
    for section, lines in sections:
        for idx, line in enumerate(lines, 1):
            if active_token and len(active_token) >= 6 and active_token in line:
                _record(section, idx, "ACTIVE_TOKEN_LEAK", "<redacted-feedback-token>", is_secret=True)
            for m in _SECRET_RE.finditer(line):
                _record(section, idx, "SECRET_TOKEN", m.group(0), is_secret=True)
            for m in _WIN_ABS_PATH_RE.finditer(line):
                _record(section, idx, "ABS_PATH_WIN", m.group(0))
            for m in _UNC_PATH_RE.finditer(line):
                _record(section, idx, "ABS_PATH_UNC", m.group(0))
            for m in _POSIX_ABS_PATH_RE.finditer(line):
                _record(section, idx, "ABS_PATH_POSIX", m.group(0))
            for m in _TILDE_OR_ENV_PATH_RE.finditer(line):
                # Exempt the documented token file path hint itself if user quotes it.
                if m.group(0).replace("\\", "/").rstrip("`'\".,)") == "~/.config/kratos/feedback_token":
                    continue
                _record(section, idx, "ENV_OR_TILDE_PATH", m.group(0))
            for m in _EMAIL_RE.finditer(line):
                _record(section, idx, "EMAIL", m.group(0))
            allowed_url_prefix = f"//github.com/{target_repo.lower()}/"
            for m in _URI_RE.finditer(line):
                if not _is_allowed_target_url(m.group(0), target_repo):
                    _record(section, idx, "EXTERNAL_URL", m.group(0))
            for m in _IPV4_RE.finditer(line):
                _record(section, idx, "IPV4_ADDR", m.group(0))
            for m in _IPV6_CAND_RE.finditer(line):
                cand = m.group(1)
                if cand.count(":") < 2:
                    continue
                try:
                    ipaddress.IPv6Address(cand)
                except ValueError:
                    continue
                _record(section, idx, "IPV6_ADDR", m.group(0))
            for m in _FULL_UUID_RE.finditer(line):
                _record(section, idx, "FULL_UUID", m.group(0))
            for m in _HASHED_FILE_REF_RE.finditer(line):
                raw_ref = m.group(1).replace("\\", "/").lower()
                if raw_ref.startswith(allowed_url_prefix):
                    base_name = raw_ref.rsplit("/", 1)[-1]
                    if base_name in _EXEMPT_HASHED_BASENAMES:
                        continue
                else:
                    has_prefix_sep = "/" in raw_ref or (m.start() > 0 and line[m.start() - 1] in "/\\")
                    if has_prefix_sep:
                        rel_norm = raw_ref[2:] if raw_ref.startswith("./") else raw_ref
                        if ".." not in rel_norm.split("/") and not rel_norm.startswith("/") and rel_norm in _EXEMPT_PROTOCOL_FILES:
                            continue
                    elif raw_ref in _EXEMPT_HASHED_BASENAMES:
                        continue
                _record(section, idx, "HASHED_FILE_REF", m.group(0))

            masked_line = _mask_safe_protocol_tokens(line)
            env_line_only_node_exempt = (
                section == "body"
                and env_node_tag is not None
                and line.startswith("- 环境指纹：")
                and f"node:{env_node_tag}" in line
            )
            for code, rx in dyn_patterns:
                target_line = (
                    masked_line.replace(f"node:{env_node_tag}", "node:<node>")
                    if (code == "OS_USER" and env_line_only_node_exempt)
                    else masked_line
                )
                m = rx.search(target_line)
                if m:
                    _record(section, idx, code, m.group(0))

            if scan_base is not None and section != "label":
                for m in _REL_PATH_CAND_RE.finditer(masked_line):
                    cand = m.group(1)
                    if _exists_in_workspace(scan_base, cand):
                        _record(section, idx, "REL_PATH_WORKSPACE", cand)

    return findings, has_project_context
