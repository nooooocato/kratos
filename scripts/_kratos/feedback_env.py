"""Zero-leak environment & machine-node fingerprint collector for Kratos feedback."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import sys

from .git_core import run_git

MAX_NODE_FILE_BYTES = 256
_NODE_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,23}$")
_UUID_OR_HEX_RE = re.compile(r"^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$|^[0-9a-fA-F]{8,64}$")
_ALLOWED_SHELLS: frozenset[str] = frozenset({"pwsh", "powershell", "bash", "zsh", "fish", "sh", "cmd"})
_ENV_LINE_PREFIX = "- 环境指纹："
_ENV_LINE_RE = re.compile(r"(?m)^- 环境指纹：.*$")


def default_node_file() -> Path:
    override = os.environ.get("KRATOS_FEEDBACK_NODE_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "kratos" / "feedback_node"


def _validate_node_label(raw: str, source_desc: str) -> str:
    val = raw.lstrip("\ufeff").strip()
    if not val:
        return ""
    if not _NODE_LABEL_RE.fullmatch(val):
        raise ValueError(
            f"invalid {source_desc} `{val}` (expected 1-24 ASCII chars: A-Za-z0-9_.- starting with alphanumeric)."
        )
    return val


def _anon_node_hash(raw_host: str) -> str:
    digest = hashlib.sha256((raw_host or "unknown").lower().encode()).hexdigest()[:6]
    return f"h:{digest}"


def _read_raw_hostname() -> str:
    try:
        host = socket.gethostname().strip()
        if host:
            return host
    except Exception:  # noqa: BLE001
        pass
    return (os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME") or "").strip()


def resolve_node_label(explicit: str | None = None) -> tuple[str, bool]:
    """Return `(node_tag, is_host_or_named)`.

    Priority: `--node` > `KRATOS_FEEDBACK_NODE` > `~/.config/kratos/feedback_node` >
    local short OS hostname (e.g. `Miao-desktop`). Pass/set `anon` to emit `h:<6-hex>`.
    """
    raw_host = _read_raw_hostname()

    def _finish(val: str, src: str) -> tuple[str, bool]:
        if val.lower() == "anon":
            return _anon_node_hash(raw_host), False
        return _validate_node_label(val, src), True

    if explicit is not None and explicit.strip():
        return _finish(explicit.lstrip("\ufeff").strip(), "--node")

    env_val = os.environ.get("KRATOS_FEEDBACK_NODE", "")
    if env_val.strip():
        return _finish(env_val.lstrip("\ufeff").strip(), "KRATOS_FEEDBACK_NODE")

    node_path = default_node_file()
    if node_path.is_file():
        try:
            with node_path.open("rb") as fh:
                raw = fh.read(MAX_NODE_FILE_BYTES + 1)
        except OSError as exc:
            raise ValueError(f"cannot read node file ({exc.strerror or type(exc).__name__}).") from exc
        if len(raw) > MAX_NODE_FILE_BYTES:
            raise ValueError("feedback_node file exceeds 256-byte limit.")
        for line in raw.decode("utf-8-sig").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            return _finish(stripped, "feedback_node file")

    short_host = raw_host.split(".", 1)[0].strip() if raw_host else ""
    if short_host and _NODE_LABEL_RE.fullmatch(short_host):
        return short_host, True
    return _anon_node_hash(raw_host), False


def normalize_conv_id(raw_conv_id: str | None) -> str | None:
    """Return 8-hex conversation locator (UUID prefix if valid UUID/hex, else sha256[:8])."""
    if not raw_conv_id:
        return None
    val = raw_conv_id.strip()
    if not val:
        return None
    if _UUID_OR_HEX_RE.fullmatch(val):
        return val[:8].lower()
    return hashlib.sha256(val.encode()).hexdigest()[:8]


def _detect_os_summary() -> str:
    sys_name = platform.system()
    if sys_name == "Windows":
        try:
            ver = sys.getwindowsversion()
            if ver.major == 10 and ver.build >= 22000:
                os_part = "Windows 11"
            elif ver.major == 10:
                os_part = "Windows 10"
            else:
                os_part = f"Windows {ver.major}.{ver.minor}"
        except AttributeError:
            os_part = "Windows"
    elif sys_name == "Darwin":
        mac_ver = platform.mac_ver()[0]
        major = mac_ver.split(".", 1)[0] if mac_ver else ""
        os_part = f"macOS {major}" if major else "macOS"
    elif sys_name == "Linux":
        os_part = "Linux"
    else:
        os_part = sys_name or "UnknownOS"

    py_part = f"py{sys.version_info.major}.{sys.version_info.minor}"
    shell_part = _detect_shell()
    return f"{os_part} / {py_part}" + (f" / {shell_part}" if shell_part else "")


def _detect_shell() -> str:
    if os.environ.get("POWERSHELL_DISTRIBUTION_CHANNEL") or (
        os.name == "nt" and os.environ.get("PSModulePath")
    ):
        return "pwsh" if os.environ.get("POWERSHELL_DISTRIBUTION_CHANNEL") else "powershell"
    raw_shell = os.environ.get("SHELL", "").strip()
    if raw_shell:
        name = Path(raw_shell).stem.lower()
        if name in _ALLOWED_SHELLS:
            return name
    return ""


def _detect_kratos_version(plugin_root: Path) -> str:
    version = "unknown"
    pj = plugin_root / "plugin.json"
    if pj.is_file():
        try:
            data = json.loads(pj.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("version"), str) and data["version"].strip():
                version = data["version"].strip()
        except (OSError, ValueError):
            pass
    sha = ""
    if (plugin_root / ".git").exists():
        res = run_git(plugin_root, ["rev-parse", "--short", "HEAD"])
        if res.returncode == 0 and re.fullmatch(r"[0-9a-fA-F]{6,12}", res.stdout.strip()):
            sha = res.stdout.strip().lower()
    return f"kratos {version}@{sha}" if sha else f"kratos {version}"


def _detect_agy_fast_companion(plugin_root: Path) -> str | None:
    if shutil.which("agy-fast-mcp"):
        return "agy-fast"
    sibling = plugin_root.parent / "agy-fast" / "dist" / "mcp-server.mjs"
    if sibling.is_file():
        return "agy-fast"
    return None


def build_env_fingerprint(
    plugin_root: Path,
    *,
    explicit_node: str | None = None,
    conv_id: str | None = None,
) -> tuple[str, str | None]:
    """Build single-line environment fingerprint. Returns `(env_line, user_named_node_or_none)`."""
    node_label, is_user_named = resolve_node_label(explicit_node)
    parts = [
        _detect_kratos_version(plugin_root),
        _detect_os_summary(),
        f"node:{node_label}",
    ]
    conv_short = normalize_conv_id(conv_id)
    if conv_short:
        parts.append(f"conv:{conv_short}")
    companion = _detect_agy_fast_companion(plugin_root)
    if companion:
        parts.append(f"ext:{companion}")
    env_line = f"{_ENV_LINE_PREFIX}`{' | '.join(parts)}`"
    return env_line, (node_label if is_user_named else None)


def attach_env_line(body: str, env_line: str) -> str:
    """Idempotently place `env_line` under report heading (or replace stale env line)."""
    if _ENV_LINE_RE.search(body):
        return _ENV_LINE_RE.sub(lambda _: env_line, body, count=1)
    lines = body.split("\n")
    for idx, ln in enumerate(lines):
        if ln.startswith("# "):
            lines.insert(idx + 1, env_line)
            return "\n".join(lines)
    return body + "\n\n" + env_line
