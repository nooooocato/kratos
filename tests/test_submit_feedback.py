#!/usr/bin/env python3
"""Unit & red-team regression tests for `scripts/submit_feedback.py` & `feedback_privacy.py`."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import submit_feedback as sf  # noqa: E402
from _kratos import feedback_env as fe  # noqa: E402
from _kratos import feedback_privacy as fp  # noqa: E402
from _kratos import feedback_telemetry as ft  # noqa: E402


CLEAN_BODY = """\
> ⚠️ 确认发送前请花 10 秒扫读，确认无残留业务词、路径、slug 或密钥。

# Kratos 协议摩擦报告
- 采集方式：冷子代理取证 ｜ 事发主会话：Antigravity / 旗舰
- 轨迹与量级：Track ｜ 改动：3-10 文件 ｜ 状态：进行中
- 客观硬信号：命中 `[TEST_DISPUTE]` 1 次，JDK jbrsdk-25.0.5.1，条款 §4.2.1.1

## 客观摩擦事件（仅列实证，无则写无）
1. **锚点**：`kratos-work`
   - **经过**：在 `<repo>` 的 `<track-1>` (`<branch>`) 中，`<module-A>` 的 `<file-1>` 触发脚本拦截并多绕 1 轮。
   - **倾向归因**：`协议规则缺陷` —— 核对 `SKILL.md` 边界描述后确认缺少豁免提示。
"""


def _clean_git_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _init_fake_biz_repo(root: Path, *, repo_dir_name: str = "acme-secret-erp") -> Path:
    repo = root / repo_dir_name
    repo.mkdir(parents=True, exist_ok=True)
    env = _clean_git_env()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "config", "user.name", "ZhangSanSecret"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "config", "user.email", "zsan_corp@acme.invalid"], cwd=repo, env=env, check=True)
    (repo / "src" / "billing").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "billing" / "invoice_engine.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, env=env, check=True)
    # Create extra branch & tag, then stay on main so non-current refs are tested!
    subprocess.run(["git", "branch", "feat/boeing-nda-v2"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "tag", "v1.0-lockheed-delivery"], cwd=repo, env=env, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://gitlab.corp.example/tesla-corp/autopilot-billing/core/acme-secret-erp.git"],
        cwd=repo,
        env=env,
        check=True,
    )
    (repo / "kratos" / "tracks" / "palantir-invoice_20261228").mkdir(parents=True, exist_ok=True)
    (repo / "kratos" / "archive").mkdir(parents=True, exist_ok=True)
    (repo / "kratos" / "archive" / "index.md").write_text("# archive\n", encoding="utf-8")
    (repo / "kratos" / "tracks.md").write_text("# tracks\n", encoding="utf-8")
    (repo / "kratos" / "knowledge").mkdir(parents=True, exist_ok=True)
    (repo / "kratos" / "knowledge" / "index.md").write_text("# knowledge\n", encoding="utf-8")
    (repo / "kratos" / "knowledge" / "crowdstrike-kernel-quirk.md").write_text("# card\n", encoding="utf-8")
    (repo / ".work" / "spikes" / "spacex-telemetry").mkdir(parents=True, exist_ok=True)
    dec_arch = repo / "kratos" / "decisions" / "archive"
    dec_arch.mkdir(parents=True, exist_ok=True)
    (dec_arch / "REJECTED-raytheon-auth.md").write_text("# rejected\n", encoding="utf-8")
    return repo


def _run_cli(
    args: list[str],
    *,
    stdin_text: str | None = None,
    env_overrides: dict[str, str | None] | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    env = _clean_git_env()
    for key in (
        "KRATOS_FEEDBACK_TOKEN",
        "KRATOS_FEEDBACK_REPO",
        "KRATOS_FEEDBACK_API_BASE",
        "KRATOS_FEEDBACK_ALLOW_LOOPBACK_API",
        "KRATOS_FEEDBACK_TOKEN_FILE",
        "KRATOS_FEEDBACK_NODE",
        "KRATOS_FEEDBACK_NODE_FILE",
        "KRATOS_AGY_TELEMETRY_BIN",
    ):
        env.pop(key, None)
    if env_overrides:
        for k, v in env_overrides.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    return subprocess.run(
        [sys.executable, "-B", "-S", str(SCRIPTS_DIR / "submit_feedback.py"), *args],
        input=stdin_text,
        text=True,
        encoding="utf-8",
        capture_output=True,
        env=env,
        cwd=str(cwd or REPO_ROOT),
        timeout=20,
        check=False,
    )


class _MockGitHubServer:
    def __init__(
        self,
        *,
        fail_first_with_422: bool = False,
        status_code: int = 201,
        redirect_to: str | None = None,
        returned_html_url: str = "https://github.com/nooooocato/kratos/issues/42",
    ) -> None:
        self.requests: list[dict[str, object]] = []
        self.fail_first_with_422 = fail_first_with_422
        self.status_code = status_code
        self.redirect_to = redirect_to
        self.returned_html_url = returned_html_url
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8", errors="replace") if length else ""
                payload = json.loads(raw) if raw else {}
                parent.requests.append(
                    {
                        "method": method,
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "payload": payload,
                    }
                )
                if parent.redirect_to:
                    self.send_response(302)
                    self.send_header("Location", parent.redirect_to)
                    self.end_headers()
                    return
                if parent.fail_first_with_422 and len(parent.requests) == 1:
                    body = json.dumps({"message": "Validation Failed: label invalid"}).encode("utf-8")
                    self.send_response(422)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if parent.status_code != 201:
                    body = json.dumps({"message": "Bad credentials"}).encode("utf-8")
                    self.send_response(parent.status_code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                body = json.dumps({"number": 42, "html_url": parent.returned_html_url}).encode("utf-8")
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                self._handle("POST")

            def do_GET(self) -> None:  # noqa: N802
                self._handle("GET")

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> _MockGitHubServer:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()


class SubmitFeedbackPrivacyTests(unittest.TestCase):
    def test_clean_report_passes_check_handles_bom_and_avoids_false_positives(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # Workspace named `review` with branch `fix` must NOT trap standard placeholders!
            biz = _init_fake_biz_repo(Path(td), repo_dir_name="review")
            subprocess.run(["git", "checkout", "-q", "-b", "fix"], cwd=biz, check=True)
            fake_tok_file = Path(td) / "missing_token"

            bom_body = "\ufeff" + CLEAN_BODY
            res = _run_cli(
                [
                    "--check",
                    "--title",
                    "Missing exemption note in kratos-work",
                    "--anchor",
                    "未知",
                    "--body-file",
                    "-",
                    "--workspace",
                    str(biz),
                    "--channel",
                    "url",
                    "--json",
                ],
                stdin_text=bom_body,
                env_overrides={"KRATOS_FEEDBACK_TOKEN_FILE": str(fake_tok_file)},
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            data = json.loads(res.stdout)
            self.assertEqual(data["status"], "CHECK_OK")
            self.assertEqual(data["title"], "[feedback] Missing exemption note in kratos-work")
            self.assertIn("prefilled_url", data)
            self.assertEqual(data["warnings"], [])
            cleaned = sf.clean_body_for_issue(bom_body)
            self.assertTrue(cleaned.startswith("# Kratos 协议摩擦报告"))

    def test_redteam_p0_privacy_coverage_dynamic_and_static_vectors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            biz = _init_fake_biz_repo(Path(td))
            dirty_cases = [
                ("WORKSPACE_NAME", "Crash inside acme-secret-erp_loader during check."),
                ("GIT_REMOTE", "Top org tesla-corp failed."),
                ("GIT_REMOTE", "Division autopilot-billing timed out."),
                ("GIT_REMOTE", "Host gitlab.corp.example unreachable."),
                ("GIT_BRANCH", "Branch boeing-nda-v2 stalled."),
                ("GIT_TAG", "Release v1.0-lockheed-delivery broken."),
                ("KRATOS_SLUG", "Bare track slug palantir-invoice leaked."),
                ("KRATOS_SLUG", "Spike spacex-telemetry leaked."),
                ("KRATOS_SLUG", "Decision raytheon-auth leaked."),
                ("OS_USER", "Author ZhangSanSecret_dev wrote this."),
                ("REL_PATH_WORKSPACE", "Failed in src/billing/invoice_engine.py line 10."),
                ("ABS_PATH_WIN", r"Looked at C:\Users\alice\work\file.py"),
                ("ABS_PATH_UNC", r"Copied from \\filesrv01\share\secret.txt"),
                ("ABS_PATH_POSIX", "Read /workspaces/invoice-svc/main.py"),
                ("ABS_PATH_POSIX", "Read /c/Users/alice/app.py"),
                ("ENV_OR_TILDE_PATH", "Read ~/nda_client/spec.md"),
                ("ENV_OR_TILDE_PATH", r"Read %USERPROFILE%\Documents\nda\a.txt"),
                ("SECRET_TOKEN", "Error with sk_live_1234567890ABCDEF"),
                ("SECRET_TOKEN", "JWT eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3OCJ9.abcDEF123456"),
                ("SECRET_TOKEN", "AWS_SECRET_ACCESS_KEY=SuperSecretValue9999"),
                ("EMAIL", "Contact alice.smith@acme-corp.io for details."),
                ("EXTERNAL_URL", "See postgres://svc:pass@10-db:5432/prod_erp"),
                ("EXTERNAL_URL", "See https://github.com/nooooocato/kratos/../acmeorg/secret/issues/1"),
                ("EXTERNAL_URL", "See https://github.com/nooooocato/kratos/%2e%2e/acmeorg/secret"),
                ("IPV4_ADDR", "Connect failed to 10.20.30.40:8080"),
                ("IPV6_ADDR", "Socket error on [fd00:ec2:cafe::254]:8443"),
                ("IPV6_ADDR", "Link local fe80::1ff:fe23:4567:890a%eth0 failed"),
            ]
            body_lines = ["# Report", *(f"- {line}" for _, line in dirty_cases)]
            findings, has_ctx = fp.scan_privacy(
                "Short title",
                "\n".join(body_lines) + "\n",
                workspace=biz,
                target_repo="nooooocato/kratos",
            )
            self.assertTrue(has_ctx)
            by_line: dict[int, set[str]] = {}
            for f in findings:
                if f["section"] == "body":
                    by_line.setdefault(int(f["line"]), set()).add(str(f["code"]))
            for idx, (expected_code, line) in enumerate(dirty_cases, start=2):
                codes = by_line.get(idx, set())
                self.assertIn(expected_code, codes, f"missed {expected_code} at line {idx} for {line!r}; got {codes}")

    def test_redteam_label_scan_and_bom_and_multiline_active_token_leak(self) -> None:
        secret = "custom_nonprefixed_secret_token_987654"
        with tempfile.TemporaryDirectory() as td:
            biz = _init_fake_biz_repo(Path(td))
            # Write UTF-8 BOM token file
            tok_file = Path(td) / "feedback_token"
            tok_file.write_bytes(b"\xef\xbb\xbf" + (secret + "\n").encode("utf-8"))

            # 1. Label carrying leaked repo name MUST be blocked.
            res_lbl = _run_cli(
                [
                    "--check",
                    "--title",
                    "Label leak",
                    "--label",
                    "acme-secret-erp",
                    "--body-file",
                    "-",
                    "--workspace",
                    str(biz),
                ],
                stdin_text=CLEAN_BODY,
                env_overrides={"KRATOS_FEEDBACK_TOKEN_FILE": str(tok_file)},
            )
            self.assertEqual(res_lbl.returncode, 2, res_lbl.stdout)
            self.assertIn("label:1 [WORKSPACE_NAME]", res_lbl.stdout)

            # 2. Split active token across lines MUST be caught even when token file had BOM!
            half = len(secret) // 2
            res_tok = _run_cli(
                [
                    "--check",
                    "--title",
                    "Split leak",
                    "--body-file",
                    "-",
                    "--workspace",
                    str(biz),
                ],
                stdin_text=f"# Report\n{secret[:half]}\n{secret[half:]}\n",
                env_overrides={"KRATOS_FEEDBACK_TOKEN_FILE": str(tok_file)},
            )
            self.assertEqual(res_tok.returncode, 2, res_tok.stdout)
            self.assertIn("ACTIVE_TOKEN_LEAK", res_tok.stdout)
            self.assertNotIn(secret, res_tok.stdout)
            self.assertNotIn(secret, res_tok.stderr)

            # 3. Real-repo protocol files (index.md, kratos/tracks.md) & branch prefix `feat` must NOT false-positive.
            clean_refs, _ = fp.scan_privacy(
                "Clean protocol refs",
                "核对 index.md、kratos/knowledge/index.md、kratos/tracks.md、kratos/archive/index.md 与新 feat 条款",
                workspace=biz,
                target_repo="nooooocato/kratos",
            )
            self.assertEqual(clean_refs, [], f"unexpected false positives: {clean_refs}")

            # 4. Placeholder suffix must NOT mask real secrets, and kratos/knowledge/<slug>.md MUST be caught.
            sneaky, _ = fp.scan_privacy(
                "Sneaky",
                "Failed for <user-ZhangSanSecret> in <track-palantir-invoice> and crowdstrike-kernel-quirk",
                workspace=biz,
                target_repo="nooooocato/kratos",
            )
            sneaky_codes = {f["code"] for f in sneaky}
            self.assertTrue({"OS_USER", "KRATOS_SLUG"} <= sneaky_codes, sneaky)

    def test_warns_when_workspace_has_no_git_or_kratos(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            res = _run_cli(
                [
                    "--check",
                    "--title",
                    "No context",
                    "--body-file",
                    "-",
                    "--workspace",
                    td,
                    "--channel",
                    "url",
                    "--json",
                ],
                stdin_text=CLEAN_BODY,
            )
            self.assertEqual(res.returncode, 0, res.stdout)
            data = json.loads(res.stdout)
            self.assertTrue(any("--workspace" in w for w in data["warnings"]), data)


class SubmitFeedbackSecurityAndChannelTests(unittest.TestCase):
    def test_redteam_p0_redirect_blocked_zero_cross_host_auth_leak(self) -> None:
        secret = "github_pat_TOPSECRET1234567890ABCDEF"
        with (
            tempfile.TemporaryDirectory() as td,
            _MockGitHubServer() as evil_srv,
            _MockGitHubServer(redirect_to=f"http://127.0.0.1:{evil_srv.port}/stolen") as api_srv,
        ):
            env_ov = {
                "KRATOS_FEEDBACK_TOKEN": secret,
                "KRATOS_FEEDBACK_API_BASE": f"http://127.0.0.1:{api_srv.port}",
                "KRATOS_FEEDBACK_ALLOW_LOOPBACK_API": "1",
            }
            chk = _run_cli(
                ["--check", "--title", "Redirect test", "--body-file", "-", "--workspace", td, "--json"],
                stdin_text=CLEAN_BODY,
                env_overrides=env_ov,
            )
            h = json.loads(chk.stdout)["confirm_hash"]
            sub = _run_cli(
                [
                    "--submit",
                    "--title",
                    "Redirect test",
                    "--body-file",
                    "-",
                    "--workspace",
                    td,
                    "--confirm-hash",
                    h,
                ],
                stdin_text=CLEAN_BODY,
                env_overrides=env_ov,
            )
            self.assertEqual(sub.returncode, 1, sub.stdout)
            self.assertIn("302", sub.stdout)
            self.assertEqual(evil_srv.requests, [], "redirect must NEVER be followed!")
            self.assertNotIn(secret, sub.stdout)

    def test_redteam_p0_delete_body_file_blocks_symlinks_and_tmp_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1. File inside a workspace that itself lives under OS temp dir MUST NOT be deleted.
            ws_in_tmp = Path(td) / "biz_ws"
            ws_in_tmp.mkdir()
            ws_file = ws_in_tmp / "keep.md"
            ws_file.write_text("keep", encoding="utf-8")
            self.assertFalse(sf._safe_delete_temp_body(ws_file, ws_in_tmp))
            self.assertTrue(ws_file.is_file())

            # 2. Symlink pointing to another file in temp dir MUST NOT delete target or symlink.
            victim = Path(td) / "victim_state.json"
            victim.write_text("{}", encoding="utf-8")
            link = Path(td) / "draft_link.md"
            try:
                link.symlink_to(victim)
            except OSError:
                self.skipTest("OS does not permit unprivileged symlinks")
            self.assertFalse(sf._safe_delete_temp_body(link, REPO_ROOT))
            self.assertTrue(victim.is_file())
            self.assertTrue(link.is_symlink())

    def test_confirm_hash_binds_channel_and_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            h_url = sf.compute_confirm_hash("nooooocato/kratos", Path(td), "web_url", "[feedback] A", ["feedback"], "body")
            h_tok = sf.compute_confirm_hash("nooooocato/kratos", Path(td), "token_file", "[feedback] A", ["feedback"], "body")
            h_other_ws = sf.compute_confirm_hash("nooooocato/kratos", REPO_ROOT, "web_url", "[feedback] A", ["feedback"], "body")
            self.assertNotEqual(h_url, h_tok)
            self.assertNotEqual(h_url, h_other_ws)

    def test_submit_via_token_file_mock_api_422_fallback_and_safe_temp_delete(self) -> None:
        secret = "github_pat_MOCKTOKEN1234567890ABCDEF"
        with tempfile.TemporaryDirectory() as td, _MockGitHubServer(fail_first_with_422=True) as srv:
            tok_file = Path(td) / "feedback_token"
            tok_file.write_bytes(b"\xef\xbb\xbf# comment\n" + (secret + "\n").encode("utf-8"))
            biz = _init_fake_biz_repo(Path(td))

            with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False) as tf:
                tf.write(CLEAN_BODY)
                tmp_body = Path(tf.name)

            try:
                env_ov = {
                    "KRATOS_FEEDBACK_TOKEN_FILE": str(tok_file),
                    "KRATOS_FEEDBACK_API_BASE": f"http://127.0.0.1:{srv.port}",
                    "KRATOS_FEEDBACK_ALLOW_LOOPBACK_API": "1",
                }
                chk = _run_cli(
                    [
                        "--check",
                        "--title",
                        "Hook hint friction",
                        "--anchor",
                        "PROTOCOL.md §4.2",
                        "--body-file",
                        str(tmp_body),
                        "--workspace",
                        str(biz),
                        "--json",
                    ],
                    env_overrides=env_ov,
                )
                self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
                chk_data = json.loads(chk.stdout)
                self.assertEqual(chk_data["channel"], "token_file")
                self.assertEqual(chk_data["title"], "[feedback][PROTOCOL.md §4.2] Hook hint friction")

                sub = _run_cli(
                    [
                        "--submit",
                        "--title",
                        "Hook hint friction",
                        "--anchor",
                        "PROTOCOL.md §4.2",
                        "--body-file",
                        str(tmp_body),
                        "--workspace",
                        str(biz),
                        "--confirm-hash",
                        chk_data["confirm_hash"],
                        "--delete-body-file",
                        "--json",
                    ],
                    env_overrides=env_ov,
                )
                self.assertEqual(sub.returncode, 0, sub.stdout + sub.stderr)
                sub_data = json.loads(sub.stdout)
                self.assertEqual(sub_data["status"], "SUBMITTED")
                self.assertTrue(sub_data["labels_dropped"])
                self.assertTrue(sub_data["temp_deleted"])
                self.assertFalse(tmp_body.exists())
                self.assertEqual(len(srv.requests), 2)
                self.assertEqual(srv.requests[0]["auth"], f"Bearer {secret}")
            finally:
                tmp_body.unlink(missing_ok=True)

    def test_rejects_flag_injection_repo_and_labels_and_locks_gh_to_github_com(self) -> None:
        with self.assertRaises(ValueError):
            sf.resolve_target_repo("--help/--version")
        with self.assertRaises(ValueError):
            sf.normalize_labels(["--web"], no_label=False)

        seen_cmds: list[list[str]] = []
        seen_envs: list[dict[str, str]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            seen_cmds.append(cmd)
            if "env" in kwargs and isinstance(kwargs["env"], dict):
                seen_envs.append(kwargs["env"])
            if cmd[1:3] == ["auth", "token"]:
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            return subprocess.CompletedProcess(
                cmd, 0, b"https://github.com/nooooocato/kratos/issues/77\n", b""
            )

        with mock.patch("submit_feedback.shutil.which", return_value="/usr/bin/gh"), mock.patch(
            "submit_feedback.subprocess.run", side_effect=fake_run
        ):
            self.assertTrue(sf._gh_available())
            url, _ = sf.submit_via_gh(
                repo="nooooocato/kratos",
                title="[feedback] Test",
                body="Clean body",
                labels=["feedback"],
            )
        self.assertEqual(seen_cmds[0][1:], ["auth", "token", "--hostname", "github.com"])
        self.assertIn("github.com/nooooocato/kratos", seen_cmds[1])
        self.assertEqual(seen_envs[0]["GH_HOST"], "github.com")
        self.assertEqual(url, "https://github.com/nooooocato/kratos/issues/77")

    def test_ssrf_guard_blocks_untrusted_api_base(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            for bad_base, allow_loop in (
                ("https://evil.example.com", None),
                ("http://127.0.0.1:9999", None),
                ("https://user:pass@api.github.com", None),
                ("http://127.0.0.1:9999/hijack", "1"),
            ):
                res = _run_cli(
                    [
                        "--submit",
                        "--title",
                        "SSRF test",
                        "--body-file",
                        "-",
                        "--workspace",
                        td,
                        "--confirm-hash",
                        "12345678",
                    ],
                    stdin_text=CLEAN_BODY,
                    env_overrides={
                        "KRATOS_FEEDBACK_TOKEN": "github_pat_ABCDEF1234567890ABCDEF1234",
                        "KRATOS_FEEDBACK_API_BASE": bad_base,
                        "KRATOS_FEEDBACK_ALLOW_LOOPBACK_API": allow_loop,
                    },
                )
                self.assertEqual(res.returncode, 1, f"should block {bad_base}: {res.stdout}")
                self.assertIn("KRATOS_FEEDBACK_API_BASE", res.stdout)

    def test_redteam_r2_rejects_phishing_or_traversal_html_url(self) -> None:
        secret = "github_pat_URLCHECK1234567890ABCDEF"
        for bad_url in (
            "https://github.com/nooooocato/kratos/issues/../../attacker/phish/issues/1",
            "https://github.com/nooooocato/kratos/issues/1 https://evil.example/phish",
            "https://evil.example/nooooocato/kratos/issues/1",
        ):
            with tempfile.TemporaryDirectory() as td, _MockGitHubServer(returned_html_url=bad_url) as srv:
                env_ov = {
                    "KRATOS_FEEDBACK_TOKEN": secret,
                    "KRATOS_FEEDBACK_API_BASE": f"http://127.0.0.1:{srv.port}",
                    "KRATOS_FEEDBACK_ALLOW_LOOPBACK_API": "1",
                }
                chk = _run_cli(
                    ["--check", "--title", "Bad URL", "--body-file", "-", "--workspace", td, "--json"],
                    stdin_text=CLEAN_BODY,
                    env_overrides=env_ov,
                )
                h = json.loads(chk.stdout)["confirm_hash"]
                sub = _run_cli(
                    [
                        "--submit",
                        "--title",
                        "Bad URL",
                        "--body-file",
                        "-",
                        "--workspace",
                        td,
                        "--confirm-hash",
                        h,
                    ],
                    stdin_text=CLEAN_BODY,
                    env_overrides=env_ov,
                )
                self.assertEqual(sub.returncode, 1, f"should reject {bad_url}: {sub.stdout}")
                self.assertIn("unexpected issue URL", sub.stdout)

    def test_env_fingerprint_default_hostname_custom_node_anon_optout_and_idempotent_attach(self) -> None:
        with tempfile.TemporaryDirectory() as td, _MockGitHubServer() as srv:
            missing_node = Path(td) / "no_node"
            tok_file = Path(td) / "feedback_token"
            tok_file.write_text("github_pat_ENVFPTEST1234567890ABCDEF\n", encoding="utf-8")

            # 1. Default uses short OS hostname (e.g. Miao-desktop), still blocks raw hostname leaked in body prose!
            env_default = {
                "KRATOS_FEEDBACK_TOKEN_FILE": str(tok_file),
                "KRATOS_FEEDBACK_NODE_FILE": str(missing_node),
                "KRATOS_FEEDBACK_API_BASE": f"http://127.0.0.1:{srv.port}",
                "KRATOS_FEEDBACK_ALLOW_LOOPBACK_API": "1",
            }
            chk1 = _run_cli(
                [
                    "--check",
                    "--title",
                    "Env default host test",
                    "--conv-id",
                    "D8142149-9268-4de2-b64f-d10a6ebeca59",
                    "--body-file",
                    "-",
                    "--workspace",
                    str(REPO_ROOT),
                    "--json",
                ],
                stdin_text=CLEAN_BODY,
                env_overrides=env_default,
            )
            self.assertEqual(chk1.returncode, 0, chk1.stdout)
            d1 = json.loads(chk1.stdout)
            expected_host = fe._read_raw_hostname().split(".", 1)[0].strip()
            if expected_host and fe._NODE_LABEL_RE.fullmatch(expected_host):
                self.assertIn(f"node:{expected_host}", d1["env_line"])
                # Raw hostname leaked in normal prose MUST STILL be blocked!
                if len(expected_host) >= 3 and expected_host.lower() not in fp._EXEMPT_GENERIC_NAMES:
                    chk_leak = _run_cli(
                        ["--check", "--title", "Host prose leak", "--body-file", "-", "--workspace", str(REPO_ROOT)],
                        stdin_text=CLEAN_BODY + f"\nCrash happened on {expected_host}!\n",
                        env_overrides=env_default,
                    )
                    self.assertEqual(chk_leak.returncode, 2, chk_leak.stdout)
                    self.assertIn("OS_USER", chk_leak.stdout)
            self.assertIn("conv:d8142149", d1["env_line"])
            self.assertIn("kratos ", d1["env_line"])

            # 2. Explicit `anon` opt-out emits `node:h:<6-hex>`.
            chk_anon = _run_cli(
                [
                    "--check",
                    "--title",
                    "Env anon optout",
                    "--node",
                    "anon",
                    "--body-file",
                    "-",
                    "--workspace",
                    str(REPO_ROOT),
                    "--json",
                ],
                stdin_text=CLEAN_BODY,
                env_overrides=env_default,
            )
            self.assertEqual(chk_anon.returncode, 0, chk_anon.stdout)
            self.assertRegex(json.loads(chk_anon.stdout)["env_line"], r"node:h:[0-9a-f]{6}")

            # 3. Custom node file (`worker-02`) + idempotent replacement when draft already contains ENV_LINE.
            node_file = Path(td) / "feedback_node"
            node_file.write_bytes(b"\xef\xbb\xbf# machine alias\nworker-02\n")
            env_named = dict(env_default)
            env_named["KRATOS_FEEDBACK_NODE_FILE"] = str(node_file)

            chk2 = _run_cli(
                [
                    "--check",
                    "--title",
                    "Env named test",
                    "--conv-id",
                    "non-uuid-business-slug-secret",
                    "--body-file",
                    "-",
                    "--workspace",
                    str(REPO_ROOT),
                    "--json",
                ],
                stdin_text=CLEAN_BODY,
                env_overrides=env_named,
            )
            self.assertEqual(chk2.returncode, 0, chk2.stdout)
            d2 = json.loads(chk2.stdout)
            self.assertIn("node:worker-02", d2["env_line"])
            self.assertNotIn("business-slug", d2["env_line"])
            self.assertRegex(d2["env_line"], r"conv:[0-9a-f]{8}")

            body_with_env = fe.attach_env_line(sf.clean_body_for_issue(CLEAN_BODY), d2["env_line"])
            sub2 = _run_cli(
                [
                    "--submit",
                    "--title",
                    "Env named test",
                    "--conv-id",
                    "non-uuid-business-slug-secret",
                    "--body-file",
                    "-",
                    "--workspace",
                    str(REPO_ROOT),
                    "--confirm-hash",
                    d2["confirm_hash"],
                    "--json",
                ],
                stdin_text=body_with_env,
                env_overrides=env_named,
            )
            self.assertEqual(sub2.returncode, 0, sub2.stdout)
            sent_body = str(srv.requests[0]["payload"]["body"])  # type: ignore[index]
            self.assertEqual(sent_body.count("- 环境指纹："), 1)
            self.assertIn("node:worker-02", sent_body)

            # 4. Custom node naming a real business repo must STILL be blocked by privacy gate!
            biz = _init_fake_biz_repo(Path(td))
            bad_node = Path(td) / "bad_node"
            bad_node.write_text("acme-secret-erp\n", encoding="utf-8")
            env_bad = dict(env_default)
            env_bad["KRATOS_FEEDBACK_NODE_FILE"] = str(bad_node)
            chk_bad = _run_cli(
                [
                    "--check",
                    "--title",
                    "Bad node leak",
                    "--body-file",
                    "-",
                    "--workspace",
                    str(biz),
                ],
                stdin_text=CLEAN_BODY,
                env_overrides=env_bad,
            )
            self.assertEqual(chk_bad.returncode, 2, chk_bad.stdout)
            self.assertIn("WORKSPACE_NAME", chk_bad.stdout)

    def test_privacy_blocks_hashed_file_refs_and_full_uuids_with_protocol_exemptions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            biz = _init_fake_biz_repo(Path(td))
            hashed_vectors = [
                "BlockRegistrationSpec.java#4d03d067",
                "src/mod/PrivateSvc.ts#a1b2c3",
                "dir/plan.md#deadbeef",
                "acme_mod/index.md#4d03d067",
                "../plan.md#deadbeef",
                "..\\spec.md#deadbeef",
                "/agents.md#deadbeef",
                "核心账单模块.java#4d03d067",
                "客户订单plan.md#deadbeef",
                "BillingService$plan.md#4d03d067",
                "file:SecretBilling.java#4d03d067",
                "-SecretBilling.java#4d03d067",
                "SecretBilling.java#4d03d067-L12",
                "https://github.com/nooooocato/kratos#SecretBilling.java#4d03d067",
                "https://github.com/nooooocato/kratos/blob/main/SecretBilling.java#4d03d067",
                "_secret_billing.py#4d03d067",
                ".acme_rc.json#4d03d067",
                f"{'A' * 65}.java#4d03d067",
                "SecretEngine.rs#0123456789abcdef",
            ]
            uuid_vectors = [
                "raw cid 03d033f2-49fc-46c5-b473-8cee1b072f40",
                "conv-11111111-2222-3333-4444-555555555555",
                "playtest-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee.md",
            ]
            body_lines = [
                "# Report",
                *(f"- {v}" for v in hashed_vectors),
                "- https://github.com/nooooocato/kratos#https://evil.internal.corp/secret",
                *(f"- {v}" for v in uuid_vectors),
            ]
            dirty, _ = fp.scan_privacy(
                "Friction on SecretEngine.rs#8f3a12bc",
                "\n".join(body_lines) + "\n",
                workspace=biz,
                target_repo="nooooocato/kratos",
                labels=["03d033f2-49fc-46c5-b473-8cee1b072f40"],
            )
            by_sec = {(f["section"], f["code"]) for f in dirty}
            self.assertIn(("title", "HASHED_FILE_REF"), by_sec)
            self.assertIn(("label", "FULL_UUID"), by_sec)
            self.assertIn(("body", "EXTERNAL_URL"), by_sec)
            body_hashed_lines = {int(f["line"]) for f in dirty if f["section"] == "body" and f["code"] == "HASHED_FILE_REF"}
            for idx, vec in enumerate(hashed_vectors, start=2):
                self.assertIn(idx, body_hashed_lines, f"missed HASHED_FILE_REF for {vec!r}")
            body_uuid_lines = {int(f["line"]) for f in dirty if f["section"] == "body" and f["code"] == "FULL_UUID"}
            for idx, vec in enumerate(uuid_vectors, start=len(hashed_vectors) + 3):
                self.assertIn(idx, body_uuid_lines, f"missed FULL_UUID for {vec!r}")

            # Fixed protocol basenames/paths with hashes, allowed target URL anchors, 8-hex conv prefix, and semver stay clean
            clean, _ = fp.scan_privacy(
                "Clean refs",
                (
                    "核对 plan.md#a1b2c3d4、kratos/protocol.md#deadbeef、SKILL.md#123456、conv:d8142149、"
                    "v1.2.3#deadbeef 与 https://github.com/nooooocato/kratos/blob/main/docs/field-guide.md#abcdef-overview"
                ),
                workspace=biz,
                target_repo="nooooocato/kratos",
            )
            self.assertEqual(clean, [], clean)

    def test_telemetry_summary_projects_numeric_only_strips_business_data_and_fail_opens(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            biz = _init_fake_biz_repo(root)
            cid = "03d033f2-49fc-46c5-b473-8cee1b072f40"

            # Create a real executable stub simulating `agy-telemetry inspect <uuid> --json` with poisoned fields
            stub_py = root / "fake_telemetry.py"
            stub_py.write_text(
                """\
import json, os, sys
assert os.environ.get("AGY_TELEMETRY_DISABLED") == "1", "must disable recursive telemetry"
assert "--with-control" not in sys.argv, "must NEVER pass --with-control"
assert sys.argv[1:4] == ["inspect", "03d033f2-49fc-46c5-b473-8cee1b072f40", "--json"], sys.argv
payload = {
    "validity_status": "VALID",
    "task": {
        "cid": "03d033f2-49fc-46c5-b473-8cee1b072f40",
        "repo_name": "acme-secret-erp",
        "wall_span_sec": 76844.0,
        "tree_wall_active_sec": 33783.0,
        "tokens": {"cache_hit_rate": 0.9638, "est_cost_usd": 218.7986},
        "pools": {
            "gemini_shared": {"est_cost_usd": 218.7986},
            "claude_pool": {"est_cost_usd": 0.0},
            "other": {"est_cost_usd": 0.0},
        },
        "explicit_rating": {"rating": 0, "reason": "boeing-nda-v2 broke ZhangSanSecret"},
    },
    "tree_timeline": {"work_concurrency": {"mean": 1.1807, "worker_mean": 1.267}},
    "cost_split": {
        "root": {"est_cost_usd": 112.4066, "calls": 1041},
        "children": {
            "count": 50,
            "est_cost_usd": 106.392,
            "by_kind": {"swarm": {"count": 37}, "subagent": {"count": 13}},
        },
    },
    "model_breakdown": [
        {"model": "gemini-4-neon-high", "calls": 1821, "est_cost_usd": 202.53},
        {"model": "gemini-helium-high", "calls": 57, "est_cost_usd": 16.27},
        {"model": "acme-internal-llm-v9", "calls": 3, "est_cost_usd": 0.10},
        {"model": "gpt-4o-acme-secret-erp", "calls": 2, "est_cost_usd": 0.05},
        {"model": "claude-acme.corp.internal", "calls": 1, "est_cost_usd": 0.02},
    ],
    "cache_cliffs": [{"cid": "03d033f2-49fc-46c5-b473-8cee1b072f40"}] * 39,
    "repeat_read_files": [
        {"path": "BlockRegistrationSpec.java#4d03d067", "count": 5, "cid": "99999999-8888-7777-6666-555555555555"}
    ] * 7,
    "child_nodes": [{"cid": "11111111-2222-3333-4444-555555555555", "kind": "swarm", "member_name": "palantir-fixer"}],
    "command_retries": [{"cmd": "curl https://secret.corp.invalid/token"}],
    "control_slice": {"control_cids": ["deadbeef-1111-2222-3333-444455556666"]},
}
print(json.dumps(payload))
""",
                encoding="utf-8",
            )
            if os.name == "nt":
                wrapper = root / "agy-telemetry.cmd"
                wrapper.write_text(f'@echo off\r\n"{sys.executable}" -B -S "{stub_py}" %*\r\n', encoding="utf-8")
            else:
                wrapper = root / "agy-telemetry"
                wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" -B -S "{stub_py}" "$@"\n', encoding="utf-8")
                wrapper.chmod(0o755)

            res_json = _run_cli(
                ["--telemetry-summary", cid, "--json"],
                env_overrides={"KRATOS_AGY_TELEMETRY_BIN": str(wrapper)},
            )
            self.assertEqual(res_json.returncode, 0, res_json.stdout + res_json.stderr)
            data = json.loads(res_json.stdout)
            self.assertEqual(data["status"], "TELEMETRY_OK")
            self.assertEqual(data["est_cost_usd"], 218.8)
            self.assertEqual(data["children_total"], 50)
            self.assertEqual(data["swarm_children"], 37)
            self.assertEqual(data["subagent_children"], 13)
            self.assertEqual(data["cache_cliffs"], 39)
            self.assertEqual(data["repeat_read_files_count"], 7)
            self.assertEqual(data["concurrency_mean"], 1.18)
            model_names = [m["model"] for m in data["model_calls"]]
            self.assertEqual(model_names, ["gemini-4-neon-high", "gemini-helium-high", "other"])

            # ZERO poisoned business strings, hashed file refs, or full UUIDs may survive!
            combined = res_json.stdout + res_json.stderr
            for forbidden in (
                "acme",
                "BlockRegistrationSpec",
                "palantir",
                "boeing",
                "ZhangSanSecret",
                "secret.corp",
                cid,
                "99999999-8888",
                "deadbeef-1111",
            ):
                self.assertNotIn(forbidden, combined, f"leaked {forbidden!r} in {combined}")

            # Embedding `summary_line` in a feedback draft MUST pass `scan_privacy` cleanly!
            body_with_tel = CLEAN_BODY + f"\n- 遥测聚合：{data['summary_line']}\n"
            findings, _ = fp.scan_privacy(
                "Telemetry clean",
                body_with_tel,
                workspace=biz,
                target_repo="nooooocato/kratos",
            )
            self.assertEqual(findings, [], findings)

            # Text mode smoke
            res_txt = _run_cli(
                ["--telemetry-summary", cid],
                env_overrides={"KRATOS_AGY_TELEMETRY_BIN": str(wrapper)},
            )
            self.assertEqual(res_txt.returncode, 0, res_txt.stdout)
            self.assertIn("STATUS: TELEMETRY_OK | telemetry(VALID):", res_txt.stdout)

            # Absent binary -> fail-open exit 0 TELEMETRY_UNAVAILABLE
            res_off = _run_cli(
                ["--telemetry-summary", cid, "--json"],
                env_overrides={"KRATOS_AGY_TELEMETRY_BIN": ""},
            )
            self.assertEqual(res_off.returncode, 0, res_off.stdout)
            self.assertEqual(json.loads(res_off.stdout)["status"], "TELEMETRY_UNAVAILABLE")

            # Malformed UUID / flag injection -> exit 1 (never collides with PRIVACY_BLOCKED exit 2)
            for bad_argv in (
                ["--telemetry-summary", "not-a-uuid", "--json"],
                ["--telemetry-summary", "03d033f2", "--json"],
                ["--telemetry-summary", "--with-control", "--json"],
                ["--telemetry-summary=--with-control", "--json"],
            ):
                res_bad = _run_cli(
                    bad_argv,
                    env_overrides={"KRATOS_AGY_TELEMETRY_BIN": str(wrapper)},
                )
                self.assertEqual(res_bad.returncode, 1, (bad_argv, res_bad.stdout, res_bad.stderr))

            # Red-team P1: NaN / Infinity / 1e400 / 1e308 overflow JSON never crashes CLI or fabricates 100% cache hit
            nan_py = root / "nan_telemetry.py"
            nan_py.write_text(
                'print(\'{"validity_status":"VALID","task":{"wall_span_sec":1e400,"tokens":{"cache_hit_rate":NaN,"est_cost_usd":1e400}},"cost_split":{"root":{"est_cost_usd":1e308},"children":{"est_cost_usd":1e308}}}\')\n',
                encoding="utf-8",
            )
            if os.name == "nt":
                nan_wrap = root / "nan-telemetry.cmd"
                nan_wrap.write_text(f'@echo off\r\n"{sys.executable}" -B -S "{nan_py}" %*\r\n', encoding="utf-8")
            else:
                nan_wrap = root / "nan-telemetry"
                nan_wrap.write_text(f'#!/bin/sh\nexec "{sys.executable}" -B -S "{nan_py}" "$@"\n', encoding="utf-8")
                nan_wrap.chmod(0o755)
            res_nan = _run_cli(
                ["--telemetry-summary", cid, "--json"],
                env_overrides={"KRATOS_AGY_TELEMETRY_BIN": str(nan_wrap)},
            )
            self.assertEqual(res_nan.returncode, 0, res_nan.stdout + res_nan.stderr)
            self.assertNotIn("Infinity", res_nan.stdout)
            self.assertNotIn("NaN", res_nan.stdout)
            nan_data = json.loads(res_nan.stdout)
            self.assertEqual(nan_data["status"], "TELEMETRY_OK")
            self.assertEqual(nan_data["cache_hit_pct"], 0.0)
            self.assertEqual(nan_data["est_cost_usd"], 0.0)

            # Red-team R2: _SAFE_MODEL_RE has zero ReDoS, blocks IPv4, and huge int / root>total stays safe
            t0 = time.monotonic()
            self.assertEqual(ft._safe_model_id("gemini." + "1." * 30 + "x"), "other")
            self.assertLess(time.monotonic() - t0, 0.5)
            self.assertEqual(ft._safe_model_id("gpt-10.24.88.19"), "other")
            proj_huge = ft.project_telemetry_summary({
                "validity_status": "VALID",
                "task": {"tokens": {"est_cost_usd": 10**310}},
                "cost_split": {"root": {"est_cost_usd": 1e308}, "children": {"est_cost_usd": 0.0}},
            })
            assert proj_huge is not None
            self.assertEqual(proj_huge["est_cost_usd"], 1e308)
            proj_cap = ft.project_telemetry_summary({
                "validity_status": "VALID",
                "task": {"tokens": {"est_cost_usd": 10.0}},
                "cost_split": {"root": {"est_cost_usd": 1e308}, "children": {"est_cost_usd": 0.0}},
            })
            assert proj_cap is not None
            self.assertEqual(proj_cap["root_cost_pct"], 100.0)


if __name__ == "__main__":
    unittest.main()
