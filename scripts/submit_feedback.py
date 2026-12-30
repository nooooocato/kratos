#!/usr/bin/env python3
"""Zero-dependency Kratos feedback privacy gate & GitHub issue submitter.

Design invariants (stdlib-only, `python -B -S` safe, cross-OS):
- Deterministic privacy scan (`_kratos.feedback_privacy`) blocks leaked workspace names,
  git remotes/branches/tags, Kratos track/spike slugs, OS usernames, absolute/relative
  workspace paths, secrets, emails, IPv4/IPv6, and non-target URIs before preview or submit.
- Two-stage lock: `--check` emits an 8-hex `confirm_hash` bound to canonical
  `(repo, workspace, channel, title, labels, body)`; `--submit` requires `--confirm-hash`
  and re-runs the full privacy scan.
- Three-tier auth fallback:
  1. `KRATOS_FEEDBACK_TOKEN` env var or `~/.config/kratos/feedback_token` (single-repo
     fine-grained PAT scoped only to target repo `Issues: Read and write`).
  2. Local `gh` CLI locked to `github.com` (offline token probe during `--check`).
  3. Zero-config pre-filled GitHub web issue URL (returned directly in `--check` too so
     users without PAT/`gh` need zero extra confirmation round-trip).
- Redirects are disabled (zero cross-host Authorization forwarding); secrets are never
  echoed; API base is strictly pinned to `https://api.github.com`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from _kratos.feedback_env import attach_env_line, build_env_fingerprint
from _kratos.feedback_privacy import scan_privacy, scrub_secret
from _kratos.feedback_telemetry import fetch_telemetry_summary, validate_telemetry_cid

DEFAULT_REPO = "nooooocato/kratos"
DEFAULT_API_BASE = "https://api.github.com"
DEFAULT_LABEL = "feedback"
MAX_BODY_BYTES = 64 * 1024
MAX_TOKEN_BYTES = 4096
MAX_TITLE_CHARS = 160
MAX_WEB_URL_CHARS = 6000
HTTP_TIMEOUT_SEC = 15

_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.:-]{0,49}$")
_CONFIRM_HASH_RE = re.compile(r"^[0-9a-f]{8}$")
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_LOCAL_BANNER_RE = re.compile(r"^\s*>\s*(?:⚠️|⚠|NOTE:?\s*复制发送前)")
_EMPTY_ANCHORS: frozenset[str] = frozenset({"", "未知", "无", "unknown", "none", "n/a", "-"})


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Forbid all 3xx redirects so Authorization headers can never be forwarded cross-host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"HTTP {code} redirect refused for security (cross-host credential protection)",
            headers,
            fp,
        )


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def resolve_target_repo(explicit: str | None) -> str:
    raw = (explicit or os.environ.get("KRATOS_FEEDBACK_REPO") or DEFAULT_REPO).strip()
    if not _REPO_RE.fullmatch(raw) or ".." in raw.split("/"):
        raise ValueError(
            f"invalid target repo `{raw}` (expected `owner/repo` starting with alphanumeric, no `..`)."
        )
    owner, repo = raw.split("/", 1)
    if owner in {".", ".."} or repo in {".", ".."}:
        raise ValueError(f"invalid target repo `{raw}`.")
    return raw


def resolve_api_base() -> str:
    raw = (os.environ.get("KRATOS_FEEDBACK_API_BASE") or DEFAULT_API_BASE).strip().rstrip("/")
    parsed = urllib.parse.urlparse(raw)
    if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.params:
        raise ValueError("KRATOS_FEEDBACK_API_BASE must not include credentials, query, or fragment.")
    if (
        parsed.scheme == "https"
        and parsed.hostname == "api.github.com"
        and parsed.port is None
        and parsed.path in {"", "/"}
    ):
        return DEFAULT_API_BASE
    allow_loopback = os.environ.get("KRATOS_FEEDBACK_ALLOW_LOOPBACK_API", "").strip() == "1"
    if (
        allow_loopback
        and parsed.scheme == "http"
        and parsed.hostname in {"127.0.0.1", "::1"}
        and parsed.port is not None
        and parsed.path in {"", "/"}
    ):
        return raw
    raise ValueError(
        "KRATOS_FEEDBACK_API_BASE is restricted to https://api.github.com "
        "(loopback test endpoints require KRATOS_FEEDBACK_ALLOW_LOOPBACK_API=1)."
    )


def default_token_file() -> Path:
    override = os.environ.get("KRATOS_FEEDBACK_TOKEN_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "kratos" / "feedback_token"


def _validate_token_str(raw: str, source_desc: str) -> str:
    tok = raw.lstrip("\ufeff").strip()
    if not tok:
        return ""
    if not all(0x21 <= ord(ch) <= 0x7E for ch in tok):
        raise ValueError(
            f"{source_desc} contains whitespace, control, or non-ASCII characters (expected single-line ASCII PAT)."
        )
    return tok


def load_token() -> tuple[str | None, str | None, str | None]:
    """Return `(token, source_label, warning)` using bounded read without ever logging the token."""
    env_raw = os.environ.get("KRATOS_FEEDBACK_TOKEN", "")
    if env_raw.strip():
        tok = _validate_token_str(env_raw, "KRATOS_FEEDBACK_TOKEN")
        if tok:
            return tok, "token_env", None

    tok_path = default_token_file()
    if not tok_path.is_file():
        return None, None, None

    warning: str | None = None
    if os.name != "nt":
        try:
            mode = stat.S_IMODE(tok_path.stat().st_mode)
            if mode & 0o077:
                warning = "token file permissions are wider than 0600 (recommend `chmod 600 ~/.config/kratos/feedback_token`)."
        except OSError:
            pass

    try:
        with tok_path.open("rb") as fh:
            raw = fh.read(MAX_TOKEN_BYTES + 1)
    except OSError as exc:
        raise ValueError(f"cannot read token file ({exc.strerror or type(exc).__name__}).") from exc
    if len(raw) > MAX_TOKEN_BYTES:
        raise ValueError("token file exceeds 4 KiB safety limit.")
    try:
        decoded = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("token file is not valid UTF-8.") from exc
    for line in decoded.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        tok = _validate_token_str(stripped, "token file")
        if tok:
            return tok, "token_file", warning
    return None, None, warning


def normalize_title(raw_title: str, anchor: str | None) -> str:
    cleaned = re.sub(r"\s+", " ", _CTRL_CHARS_RE.sub(" ", raw_title).strip())
    if not cleaned:
        raise ValueError("title must be non-empty.")
    anc_clean = ""
    if anchor is not None:
        anc_clean = re.sub(r"\s+", " ", _CTRL_CHARS_RE.sub(" ", anchor).strip())
        if anc_clean.lower() in _EMPTY_ANCHORS:
            anc_clean = ""
        elif "[" in anc_clean or "]" in anc_clean or len(anc_clean) > 40:
            raise ValueError(
                f"invalid --anchor `{anc_clean}` (cannot contain brackets, max 40 chars)."
            )
    if not cleaned.lower().startswith("[feedback]"):
        cleaned = f"[feedback][{anc_clean}] {cleaned}" if anc_clean else f"[feedback] {cleaned}"
    if len(cleaned) > MAX_TITLE_CHARS:
        raise ValueError(f"normalized title exceeds {MAX_TITLE_CHARS} chars ({len(cleaned)}).")
    return cleaned


def clean_body_for_issue(raw_body: str) -> str:
    text = raw_body.lstrip("\ufeff")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines and _LOCAL_BANNER_RE.match(lines[0]):
        lines.pop(0)
        while lines and not lines[0].strip():
            lines.pop(0)
    cleaned = "\n".join(lines).strip()
    if not cleaned:
        raise ValueError("report body is empty after stripping local banner.")
    return cleaned


def normalize_labels(raw_labels: list[str] | None, *, no_label: bool) -> list[str]:
    if no_label:
        return []
    items = raw_labels if raw_labels else [DEFAULT_LABEL]
    out: list[str] = []
    for raw in items:
        for part in raw.split(","):
            lbl = part.strip()
            if not lbl:
                continue
            if not _LABEL_RE.fullmatch(lbl):
                raise ValueError(f"invalid label `{lbl}` (must start with alphanumeric).")
            if lbl not in out:
                out.append(lbl)
    return out


def compute_confirm_hash(
    repo: str,
    workspace: Path,
    channel: str,
    title: str,
    labels: list[str],
    body: str,
) -> str:
    ws_norm = str(workspace.resolve()) if workspace.exists() else str(workspace)
    payload = f"{repo}\0{ws_norm}\0{channel}\0{title}\0{','.join(labels)}\0{body}".encode()
    return hashlib.sha256(payload).hexdigest()[:8]


def _gh_available() -> bool:
    """Offline check for local `gh` auth on github.com (zero network calls)."""
    gh_bin = shutil.which("gh")
    if not gh_bin:
        return False
    try:
        proc = subprocess.run(
            [gh_bin, "auth", "token", "--hostname", "github.com"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def detect_channel(requested: str, token_source: str | None) -> str:
    if requested == "url":
        return "web_url"
    if requested == "token":
        return token_source or "unavailable"
    if requested == "gh":
        return "gh_cli" if _gh_available() else "unavailable"
    if token_source:
        return token_source
    return "gh_cli" if _gh_available() else "web_url"


def build_prefilled_url(repo: str, title: str, body: str, labels: list[str]) -> tuple[str, bool]:
    base = f"https://github.com/{repo}/issues/new?"

    def _encode(cur_body: str) -> str:
        params: dict[str, str] = {"title": title, "body": cur_body}
        if labels:
            params["labels"] = ",".join(labels)
        return base + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)

    full_url = _encode(body)
    if len(full_url) <= MAX_WEB_URL_CHARS:
        return full_url, False

    suffix = "\n\n...(truncated for URL length limit; paste remaining lines if needed)"
    lo, hi = 0, len(body)
    best = _encode(suffix.strip())
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = _encode(body[:mid].rstrip() + suffix)
        if len(cand) <= MAX_WEB_URL_CHARS:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best, True


def _format_http_error(exc: urllib.error.HTTPError, repo: str, token: str) -> RuntimeError:
    detail = ""
    try:
        raw = exc.read().decode("utf-8", errors="replace")[:300]
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and parsed.get("message"):
            detail = str(parsed["message"])
    except Exception:  # noqa: BLE001
        pass
    if not detail and exc.reason:
        detail = str(exc.reason)
    detail = scrub_secret(detail, token)
    hint = ""
    if exc.code in (401, 403):
        hint = (
            f" Next: ensure your fine-grained PAT in `~/.config/kratos/feedback_token` "
            f"(Windows: `$HOME\\.config\\kratos\\feedback_token`, or KRATOS_FEEDBACK_TOKEN) "
            f"is valid and grants `Issues: Read and write` on `{repo}`."
        )
    elif exc.code == 404:
        hint = f" Next: verify target repo `{repo}` exists and token has access."
    return RuntimeError(f"GitHub API HTTP {exc.code}{(': ' + detail) if detail else ''}.{hint}")


def submit_via_token(
    *,
    api_base: str,
    repo: str,
    token: str,
    title: str,
    body: str,
    labels: list[str],
) -> tuple[str, int | None, bool]:
    url = f"{api_base}/repos/{repo}/issues"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "kratos-feedback-cli",
    }
    opener = urllib.request.build_opener(_NoRedirectHandler())

    def _post(cur_labels: list[str]) -> tuple[int, dict]:
        payload: dict[str, object] = {"title": title, "body": body}
        if cur_labels:
            payload["labels"] = cur_labels
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with opener.open(req, timeout=HTTP_TIMEOUT_SEC) as resp:
            status = int(getattr(resp, "status", 0) or resp.getcode())
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return status, data

    labels_dropped = False
    try:
        status_code, data = _post(labels)
    except urllib.error.HTTPError as exc:
        if exc.code == 422 and labels:
            labels_dropped = True
            try:
                status_code, data = _post([])
            except urllib.error.HTTPError as exc2:
                raise _format_http_error(exc2, repo, token) from exc2
        else:
            raise _format_http_error(exc, repo, token) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"network error contacting GitHub API: {scrub_secret(str(exc.reason), token)}") from exc

    if status_code != 201:
        raise RuntimeError(f"unexpected HTTP {status_code} from GitHub API (expected 201 Created).")
    html_url = str(data.get("html_url") or "").strip()
    issue_url_re = re.compile(rf"^https://github\.com/{re.escape(repo)}/issues/\d+$", re.IGNORECASE)
    if not issue_url_re.fullmatch(html_url):
        raise RuntimeError(
            f"unexpected issue URL returned by API (must match `https://github.com/{repo}/issues/<number>`)."
        )
    number = data.get("number") if isinstance(data.get("number"), int) else None
    return html_url, number, labels_dropped


def submit_via_gh(*, repo: str, title: str, body: str, labels: list[str]) -> tuple[str, bool]:
    gh_bin = shutil.which("gh")
    if not gh_bin:
        raise RuntimeError("`gh` CLI not found on PATH.")
    gh_env = dict(os.environ)
    gh_env["GH_HOST"] = "github.com"
    gh_secrets = (os.environ.get("GH_TOKEN"), os.environ.get("GITHUB_TOKEN"))

    def _run(cur_labels: list[str]) -> subprocess.CompletedProcess[bytes]:
        cmd = [gh_bin, "issue", "create", "-R", f"github.com/{repo}", "--title", title, "--body-file", "-"]
        for lbl in cur_labels:
            cmd.extend(["--label", lbl])
        return subprocess.run(
            cmd,
            input=body.encode("utf-8"),
            capture_output=True,
            env=gh_env,
            timeout=HTTP_TIMEOUT_SEC + 10,
            check=False,
        )

    labels_dropped = False
    proc = _run(labels)
    if proc.returncode != 0 and labels and "label" in proc.stderr.decode("utf-8", errors="replace").lower():
        labels_dropped = True
        proc = _run([])
    if proc.returncode != 0:
        err_txt = scrub_secret(proc.stderr.decode("utf-8", errors="replace").strip()[:300], *gh_secrets)
        raise RuntimeError(f"`gh issue create` failed (exit {proc.returncode}): {err_txt}")

    out_lines = [ln.strip() for ln in proc.stdout.decode("utf-8", errors="replace").splitlines() if ln.strip()]
    issue_url_re = re.compile(rf"^https://github\.com/{re.escape(repo)}/issues/\d+$", re.IGNORECASE)
    url = next((ln for ln in reversed(out_lines) if issue_url_re.fullmatch(ln)), "")
    if not url:
        raise RuntimeError("`gh issue create` succeeded without returning a valid GitHub issue URL.")
    return url, labels_dropped


def _read_body(body_file: str) -> tuple[str, Path | None]:
    if body_file == "-":
        raw = sys.stdin.buffer.read(MAX_BODY_BYTES + 1)
        if len(raw) > MAX_BODY_BYTES:
            raise ValueError(f"stdin body exceeds {MAX_BODY_BYTES} bytes limit.")
        return raw.decode("utf-8-sig"), None
    p = Path(body_file)
    if not p.is_file():
        raise ValueError(f"body file does not exist: {body_file}")
    with p.open("rb") as fh:
        raw = fh.read(MAX_BODY_BYTES + 1)
    if len(raw) > MAX_BODY_BYTES:
        raise ValueError(f"body file exceeds {MAX_BODY_BYTES} bytes limit.")
    return raw.decode("utf-8-sig"), p


def _safe_delete_temp_body(body_path: Path | None, workspace: Path) -> bool:
    """Safely delete a temporary draft file ONLY if regular (non-symlink), inside OS temp, and outside workspace."""
    if body_path is None:
        return False
    try:
        if body_path.is_symlink():
            return False
        parent_resolved = body_path.parent.resolve()
        tmp_root = Path(tempfile.gettempdir()).resolve()
        if not parent_resolved.is_relative_to(tmp_root):
            return False
        candidate_resolved = parent_resolved / body_path.name
        if candidate_resolved == tmp_root:
            return False
        if workspace.exists():
            ws_resolved = workspace.resolve()
            if candidate_resolved.is_relative_to(ws_resolved):
                return False
        # Re-check lstat right before unlinking the original path (never unlink a symlink target).
        st = os.lstat(body_path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return False
        os.unlink(body_path)
        return True
    except OSError:
        return False


class _FeedbackArgParser(argparse.ArgumentParser):
    """Ensure CLI usage errors exit 1, never colliding with PRIVACY_BLOCKED exit 2."""

    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        print(f"[submit_feedback] invalid arguments: {message}", file=sys.stderr)
        raise SystemExit(1)


def build_parser() -> argparse.ArgumentParser:
    parser = _FeedbackArgParser(
        description="Deterministic privacy check & GitHub issue submitter for Kratos feedback."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="Run privacy gate + offline channel probe (read-only).")
    mode.add_argument("--submit", action="store_true", help="Re-run privacy gate and submit confirmed feedback.")
    mode.add_argument(
        "--telemetry-summary",
        dest="telemetry_cid",
        metavar="UUID",
        default=None,
        help="Read-only numeric-only telemetry summary via local agy-telemetry (zero business fields).",
    )
    parser.add_argument("--title", default=None, help="Short anonymized issue title (required for --check/--submit).")
    parser.add_argument("--body-file", default=None, help="UTF-8 markdown body path, or `-` for stdin (required for --check/--submit).")
    parser.add_argument("--anchor", default=None, help="Optional Kratos anchor prefix (e.g. kratos-work).")
    parser.add_argument("--conv-id", default=None, help="Optional conversation ID (stored as 8-hex prefix/hash).")
    parser.add_argument("--node", default=None, help="Machine tag override (default: ~/.config/kratos/feedback_node or short OS hostname; pass `anon` for hash).")
    parser.add_argument("--no-env", action="store_true", help="Omit auto-collected environment fingerprint line.")
    parser.add_argument("--repo", default=None, help=f"Target owner/repo (default: KRATOS_FEEDBACK_REPO or {DEFAULT_REPO}).")
    parser.add_argument("--workspace", default=".", help="Target business workspace path to scan for leaks.")
    parser.add_argument("--label", action="append", default=None, help=f"Issue label(s) (default: {DEFAULT_LABEL}).")
    parser.add_argument("--no-label", action="store_true", help="Do not attach default feedback label.")
    parser.add_argument("--channel", choices=("auto", "token", "gh", "url"), default="auto", help="Submission channel.")
    parser.add_argument("--confirm-hash", default=None, help="Required with --submit: 8-hex confirm_hash from --check.")
    parser.add_argument(
        "--delete-body-file",
        action="store_true",
        help="Delete --body-file ONLY after remote PAT/gh submit succeeds (must be regular file in OS temp outside workspace).",
    )
    parser.add_argument("--json", dest="as_json", action="store_true", help="Emit compact JSON result.")
    return parser


def _emit(payload: dict[str, object], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
        return
    status = payload.get("status")
    if status == "PRIVACY_BLOCKED":
        print(f"STATUS: PRIVACY_BLOCKED ({len(payload['findings'])} finding(s))")  # type: ignore[arg-type]
        for f in payload["findings"]:  # type: ignore[union-attr]
            print(f"  {f['section']}:{f['line']} [{f['code']}] {f['snippet']}")
        print("Next: replace matched values with abstract placeholders (<repo>, <branch>, <track-1>, <home>, <ip>) and re-run --check.")
        return
    if status == "CHECK_OK":
        print(f"STATUS: CHECK_OK | repo={payload['repo']} | channel={payload['channel']} | confirm_hash={payload['confirm_hash']}")
        print(f"TITLE: {payload['title']}")
        if payload.get("env_line"):
            print(f"ENV_LINE: {payload['env_line']}")
        for w in payload.get("warnings") or []:  # type: ignore[union-attr]
            print(f"WARN: {w}")
        if payload.get("channel") == "web_url" and payload.get("prefilled_url"):
            trunc = " (truncated for URL limit)" if payload.get("truncated") else ""
            print(f"PREFILLED_URL{trunc}: {payload['prefilled_url']}")
            print("HINT: No PAT/gh detected; user can submit directly via PREFILLED_URL (or save a single-repo Issues-write PAT to `~/.config/kratos/feedback_token`, Windows: `$HOME\\.config\\kratos\\feedback_token`).")
        return
    if status == "SUBMITTED":
        extra = " (labels omitted by repo)" if payload.get("labels_dropped") else ""
        print(f"STATUS: SUBMITTED | channel={payload['channel']} | url={payload['url']}{extra}")
        for w in payload.get("warnings") or []:  # type: ignore[union-attr]
            print(f"WARN: {w}")
        return
    if status == "WEB_URL_FALLBACK":
        trunc = " (body truncated for URL limit)" if payload.get("truncated") else ""
        print(f"STATUS: WEB_URL_FALLBACK{trunc}")
        print(f"URL: {payload['url']}")
        print("HINT: For one-step submit next time, put a single-repo (`Issues: Read and write`) PAT on line 1 of `~/.config/kratos/feedback_token` (Windows: `$HOME\\.config\\kratos\\feedback_token`).")
        return
    if status == "TELEMETRY_OK":
        print(f"STATUS: TELEMETRY_OK | {payload['summary_line']}")
        return
    if status == "TELEMETRY_UNAVAILABLE":
        print(f"STATUS: TELEMETRY_UNAVAILABLE | {payload.get('reason', 'local agy-telemetry unavailable')}")
        return
    print(f"STATUS: ERROR | {payload.get('error', 'unknown error')}")


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    args = build_parser().parse_args(argv)
    token: str | None = None
    try:
        plugin_root = Path(__file__).resolve().parent.parent
        if args.telemetry_cid is not None:
            validate_telemetry_cid(args.telemetry_cid)
            summary = fetch_telemetry_summary(plugin_root, args.telemetry_cid)
            if summary is None:
                _emit(
                    {
                        "status": "TELEMETRY_UNAVAILABLE",
                        "reason": "agy-telemetry not installed, timed out, or conversation not indexed",
                    },
                    as_json=args.as_json,
                )
                return 0
            _emit({"status": "TELEMETRY_OK", **summary}, as_json=args.as_json)
            return 0

        if not args.title or not args.body_file:
            raise ValueError("--title and --body-file are required with --check/--submit.")
        repo = resolve_target_repo(args.repo)
        workspace = Path(args.workspace)
        title = normalize_title(args.title, args.anchor)
        labels = normalize_labels(args.label, no_label=args.no_label)
        raw_body, body_path = _read_body(args.body_file)
        cleaned_body = clean_body_for_issue(raw_body)
        env_line: str | None = None
        env_node_tag: str | None = None
        if not args.no_env:
            env_line, user_node = build_env_fingerprint(
                plugin_root, explicit_node=args.node, conv_id=args.conv_id
            )
            cleaned_body = attach_env_line(cleaned_body, env_line)
            env_node_tag = user_node
        token, token_source, token_warn = load_token()
        api_base = (
            resolve_api_base()
            if (args.submit and args.channel in ("auto", "token") and token)
            else DEFAULT_API_BASE
        )

        findings, has_project_context = scan_privacy(
            title,
            cleaned_body,
            workspace=workspace,
            target_repo=repo,
            labels=labels,
            active_token=token,
            env_node_tag=env_node_tag,
        )
        if findings:
            _emit({"status": "PRIVACY_BLOCKED", "repo": repo, "findings": findings}, as_json=args.as_json)
            return 2

        warnings: list[str] = []
        if token_warn:
            warnings.append(token_warn)
        if not has_project_context:
            warnings.append(
                "workspace has no .git or kratos/; dynamic repo/branch/slug checks inactive (pass --workspace <repo_root>)."
            )

        channel = detect_channel(args.channel, token_source)
        confirm_hash = compute_confirm_hash(repo, workspace, channel, title, labels, cleaned_body)

        if args.check:
            payload: dict[str, object] = {
                "status": "CHECK_OK",
                "repo": repo,
                "title": title,
                "labels": labels,
                "channel": channel,
                "confirm_hash": confirm_hash,
                "env_line": env_line,
                "warnings": warnings,
            }
            if channel == "web_url":
                prefilled, truncated = build_prefilled_url(repo, title, cleaned_body, labels)
                payload["prefilled_url"] = prefilled
                payload["truncated"] = truncated
            _emit(payload, as_json=args.as_json)
            return 0

        req_hash = (args.confirm_hash or "").strip().lower()
        if not _CONFIRM_HASH_RE.fullmatch(req_hash) or req_hash != confirm_hash:
            raise ValueError(
                f"confirm_hash mismatch or missing (got `{args.confirm_hash or ''}`). "
                "Next: run `--check` on the exact reviewed draft, get user approval, then pass its 8-hex `--confirm-hash`."
            )
        if channel == "unavailable":
            raise RuntimeError(
                f"requested channel `{args.channel}` is not configured on this machine. "
                "Next: configure `~/.config/kratos/feedback_token`, run `gh auth login`, or use `--channel auto`."
            )

        if channel in ("token_env", "token_file"):
            assert token is not None
            issue_url, issue_num, labels_dropped = submit_via_token(
                api_base=api_base, repo=repo, token=token, title=title, body=cleaned_body, labels=labels
            )
            deleted = _safe_delete_temp_body(body_path, workspace) if args.delete_body_file else False
            _emit(
                {
                    "status": "SUBMITTED",
                    "repo": repo,
                    "channel": channel,
                    "url": issue_url,
                    "number": issue_num,
                    "labels_dropped": labels_dropped,
                    "temp_deleted": deleted,
                    "warnings": warnings,
                },
                as_json=args.as_json,
            )
            return 0

        if channel == "gh_cli":
            issue_url, labels_dropped = submit_via_gh(repo=repo, title=title, body=cleaned_body, labels=labels)
            deleted = _safe_delete_temp_body(body_path, workspace) if args.delete_body_file else False
            _emit(
                {
                    "status": "SUBMITTED",
                    "repo": repo,
                    "channel": channel,
                    "url": issue_url,
                    "labels_dropped": labels_dropped,
                    "temp_deleted": deleted,
                    "warnings": warnings,
                },
                as_json=args.as_json,
            )
            return 0

        web_url, truncated = build_prefilled_url(repo, title, cleaned_body, labels)
        _emit(
            {
                "status": "WEB_URL_FALLBACK",
                "repo": repo,
                "channel": "web_url",
                "url": web_url,
                "truncated": truncated,
                "temp_deleted": False,
                "warnings": warnings,
            },
            as_json=args.as_json,
        )
        return 0
    except Exception as exc:  # noqa: BLE001
        _emit({"status": "ERROR", "error": scrub_secret(str(exc), token)}, as_json=args.as_json)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
