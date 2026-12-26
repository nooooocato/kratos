#!/usr/bin/env python3
"""Unit & red-team tests for Kratos Antigravity lifecycle hooks (`hooks/kratos_hook.py`)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOK_SCRIPT = REPO_ROOT / "hooks" / "kratos_hook.py"
HOOKS_JSON = REPO_ROOT / "hooks.json"


def run_hook(
    payload: object,
    *,
    raw_stdin: bytes | str | None = None,
    disable_utf8_mode: bool = False,
    extra_env: dict[str, str | None] | None = None,
) -> tuple[int, dict]:
    if raw_stdin is not None:
        stdin_bytes = raw_stdin.encode("utf-8") if isinstance(raw_stdin, str) else raw_stdin
    else:
        stdin_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    cmd = [sys.executable, "-B", "-S"]
    env = os.environ.copy()
    if disable_utf8_mode:
        cmd.extend(["-X", "utf8=0"])
        env["PYTHONUTF8"] = "0"
    if extra_env:
        for k, v in extra_env.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    cmd.append(str(HOOK_SCRIPT))

    proc = subprocess.run(
        cmd,
        input=stdin_bytes,
        capture_output=True,
        cwd=str(REPO_ROOT),
        env=env,
        check=False,
    )
    out = json.loads(proc.stdout.decode("utf-8"))
    return proc.returncode, out


def make_kratos_ws(root: Path, name: str = "biz-repo") -> Path:
    ws = root / name
    (ws / ".git").mkdir(parents=True, exist_ok=True)
    (ws / "kratos").mkdir(parents=True, exist_ok=True)
    (ws / "kratos" / "PROTOCOL.md").write_text("# Kratos\n", encoding="utf-8")
    return ws


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


class KratosHookTests(unittest.TestCase):
    def test_hooks_json_is_valid_and_python_first_polyglot(self) -> None:
        data = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))
        guard = data["kratos-guard"]
        self.assertTrue(guard["enabled"])
        cmds = [
            h["command"]
            for grp in guard["PreToolUse"]
            for h in grp["hooks"]
        ] + [h["command"] for h in guard["PreInvocation"]]
        self.assertEqual(len(cmds), 2)
        for cmd in cmds:
            self.assertIn("hooks/kratos_hook.py", cmd)
            self.assertLess(cmd.index("python "), cmd.index("python3 "))
            self.assertIn("py -3 ", cmd)

    def test_fail_open_on_empty_malformed_relative_or_non_kratos_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            plain = Path(td) / "plain"
            plain.mkdir()
            for raw in ("", "   ", "{broken json", "[]", '"str"'):
                rc, out = run_hook(None, raw_stdin=raw)
                self.assertEqual(rc, 0)
                self.assertEqual(out, {})

            for bad_cwd in (str(plain), ".", "relative/path"):
                rc, out = run_hook({
                    "hookEventName": "PreToolUse",
                    "cwd": bad_cwd,
                    "modelName": "gemini-4-neon-xhigh",
                    "toolCall": {
                        "name": "invoke_subagent",
                        "args": {"TypeName": "research", "Model": "inherit"},
                    },
                })
                self.assertEqual(rc, 0)
                self.assertEqual(out, {}, bad_cwd)

    def test_redteam_c1_utf8_io_under_non_utf8_windows_codepage(self) -> None:
        """C1: -X utf8=0 must not corrupt emojis, non-ASCII paths, or GBK 0x5C escapes."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = make_kratos_ws(root, name="项目-kratos-José")
            art = root / "产物-art"
            tp = root / "日志" / "transcript.jsonl"
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "修\"bug\""},
                {"step_index": 5, "type": "PLANNER_RESPONSE", "input_tokens": 260000, "cache_read_tokens": 0},
            ])

            # 1. Odometer emoji output must succeed under -X utf8=0 without poisoning state
            rc_o, out_o = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "c1-utf8-cid",
                "rootConversationId": "c1-utf8-cid",
                "transcriptPath": str(tp),
                "artifactDirectoryPath": str(art),
                "lastUserInput": '修"引号"测试',
            }, disable_utf8_mode=True)
            self.assertEqual(rc_o, 0)
            self.assertIn("injectSteps", out_o)
            self.assertIn("260K", out_o["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

            # 2. GBK 0x5C trail-byte + non-ASCII path must still deny flagship inherit
            rc_d, out_d = run_hook({
                "hookEventName": "PreToolUse",
                "cwd": str(ws),
                "modelName": "gemini-4-neon-xhigh",
                "lastUserInput": '修"foo"和测\\bar',
                "toolCall": {
                    "name": "invoke_subagent",
                    "args": {"TypeName": "self", "Model": "inherit", "Prompt": '修"foo"'},
                },
            }, disable_utf8_mode=True)
            self.assertEqual(rc_d, 0)
            self.assertEqual(out_d.get("decision"), "deny")

    def test_deep_subdir_inside_kratos_repo_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = make_kratos_ws(Path(td))
            sub = ws / "a" / "b" / "c" / "d" / "e" / "f" / "g" / "h" / "i" / "j"
            sub.mkdir(parents=True)
            rc, out = run_hook({
                "hookEventName": "PreToolUse",
                "cwd": str(sub),
                "modelName": "gemini-4-neon-xhigh",
                "toolCall": {
                    "name": "invoke_subagent",
                    "args": {"TypeName": "research", "Model": "inherit"},
                },
            })
            self.assertEqual(rc, 0)
            self.assertEqual(out.get("decision"), "deny")

    def test_swarm_add_guard_mentions_only_false_sharded_tasks_and_worker_names(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = make_kratos_ws(Path(td))
            # Missing mentions_only -> overwritten
            rc, out = run_hook({
                "hookEventName": "PreToolUse",
                "cwd": str(ws),
                "toolCall": {
                    "name": "swarm",
                    "args": {
                        "action": "add",
                        "name": "coder-1",
                        "brief": "Implement shard A in src/a.py.",
                    },
                },
            })
            self.assertEqual(rc, 0)
            self.assertEqual(out["decision"], "allow")
            self.assertIn("mentions_only=true", out["overwrite"]["brief"])

            # M2: mentions_only=false MUST NOT bypass guard; monitor-service MUST NOT be exempted
            for args in (
                {"action": "add", "name": "coder-2", "brief": "Use swarm_wait(mentions_only=false)."},
                {"action": "add", "name": "monitor-service", "brief": "Fix monitor service bug."},
                {"action": "add", "name": "coder", "tasks": ["Shard A", "Shard B"]},
            ):
                rc_m, out_m = run_hook({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {"name": "swarm", "args": args},
                })
                self.assertEqual(rc_m, 0)
                self.assertEqual(out_m.get("decision"), "allow", args)
                self.assertIn("mentions_only=true", out_m["overwrite"]["brief"], args)

            # Compliant mentions_only=true (with fast-cli hint disabled) / non-add / true monitor|narrator(-N) -> untouched ({})
            for extra in (
                {"action": "add", "name": "coder-3", "brief": "Wait with swarm_wait(mentions_only=true)."},
                {"action": "add", "name": "coder-4", "brief": "Pass mentions_only: true."},
                {"action": "status"},
                {"action": "kill", "name": "coder-1"},
                {"action": "add", "name": "monitor", "brief": "Run timer loop."},
                {"action": "add", "name": "monitor-1", "brief": "Run timer loop."},
                {"action": "add", "name": "narrator-2", "brief": "Update overview."},
            ):
                rc3, out3 = run_hook(
                    {
                        "hookEventName": "PreToolUse",
                        "cwd": str(ws),
                        "toolCall": {"name": "swarm", "args": extra},
                    },
                    extra_env={"KRATOS_DISABLE_FAST_HINT": "1"},
                )
                self.assertEqual(rc3, 0)
                self.assertEqual(out3, {}, extra)

    def test_swarm_add_fast_cli_detection_dedup_exempt_and_350k_goal_guard(self) -> None:
        import importlib.util
        from unittest import mock

        spec = importlib.util.spec_from_file_location("kratos_hook_fast_mod", HOOK_SCRIPT)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = make_kratos_ws(root)

            # 1. When agy-fast-mcp is on PATH, brief gets Fast-CLI line alongside or independent of mentions_only
            with mock.patch.dict(os.environ, {"KRATOS_DISABLE_FAST_HINT": ""}, clear=False), mock.patch.object(
                mod.shutil, "which", side_effect=lambda exe: "/usr/bin/agy-fast-mcp" if exe == "agy-fast-mcp" else None
            ):
                out_both = mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {"name": "swarm", "args": {"action": "add", "name": "coder-a", "brief": "Do X."}},
                })
                self.assertEqual(out_both["decision"], "allow")
                self.assertIn("[Kratos Guard]", out_both["overwrite"]["brief"])
                self.assertIn("[Kratos Fast-CLI]", out_both["overwrite"]["brief"])
                self.assertIn("agy-fast-mcp --cli", out_both["overwrite"]["brief"])

                out_fast_only = mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {
                        "name": "swarm",
                        "args": {"action": "add", "name": "coder-b", "brief": "Use swarm_wait(mentions_only=true)."},
                    },
                })
                self.assertEqual(out_fast_only["decision"], "allow")
                self.assertNotIn("[Kratos Guard]", out_fast_only["overwrite"]["brief"])
                self.assertIn("[Kratos Fast-CLI]", out_fast_only["overwrite"]["brief"])

                # Already mentions agy-fast --cli + mentions_only=true -> untouched ({})
                out_dup = mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {
                        "name": "swarm",
                        "args": {
                            "action": "add",
                            "name": "coder-c",
                            "brief": "Use swarm_wait(mentions_only=true) and agy-fast-mcp --cli.",
                        },
                    },
                })
                self.assertEqual(out_dup, {})

                # H4-3: tasks mentioning agy-fast or brief mentioning agy-fast without --cli MUST NOT suppress Fast-CLI
                for args_h43 in (
                    {
                        "action": "add",
                        "name": "coder",
                        "brief": "Fix bugs. Wait via swarm_wait(mentions_only=true).",
                        "tasks": ["Update agy-fast docs", "Fix auth.py"],
                    },
                    {
                        "action": "add",
                        "name": "coder-d",
                        "brief": "Fix agy-fast bug. Wait via swarm_wait(mentions_only=true).",
                    },
                ):
                    out_h43 = mod.dispatch({
                        "hookEventName": "PreToolUse",
                        "cwd": str(ws),
                        "toolCall": {"name": "swarm", "args": args_h43},
                    })
                    self.assertEqual(out_h43.get("decision"), "allow", args_h43)
                    self.assertIn("[Kratos Fast-CLI]", out_h43["overwrite"]["brief"], args_h43)

                # H4-2 & Round-2: JSON/quoted false, mentions_only=0, and multi-form negations MUST inject [Kratos Guard]
                for args_h42 in (
                    {
                        "action": "add",
                        "name": "coder-e",
                        "brief": "Normally mentions_only=true; use agy-fast-mcp --cli.",
                        "tasks": ['Override with {"mentions_only": false}'],
                    },
                    {
                        "action": "add",
                        "name": "coder-f",
                        "brief": 'Use mentions_only=true unless mentions_only="false"; agy-fast-mcp --cli.',
                    },
                    {
                        "action": "add",
                        "name": "coder-g",
                        "brief": "Do NOT use mentions_only=true; listen to all. Use agy-fast-mcp --cli.",
                    },
                    {
                        "action": "add",
                        "name": "coder-h",
                        "brief": "Do not use the following option:\nmentions_only=true. Use agy-fast-mcp --cli.",
                    },
                    {
                        "action": "add",
                        "name": "coder-i",
                        "brief": "Skip mentions_only=true and poll all posts. Use agy-fast-mcp --cli.",
                    },
                    {
                        "action": "add",
                        "name": "coder-j",
                        "brief": "mentions_only=true is disabled here; set mentions_only=0. Use agy-fast-mcp --cli.",
                    },
                    {
                        "action": "add",
                        "name": "coder-k",
                        "brief": "不使用 mentions_only=true。Use agy-fast-mcp --cli.",
                    },
                ):
                    out_h42 = mod.dispatch({
                        "hookEventName": "PreToolUse",
                        "cwd": str(ws),
                        "toolCall": {"name": "swarm", "args": args_h42},
                    })
                    self.assertEqual(out_h42.get("decision"), "allow", args_h42)
                    self.assertIn("[Kratos Guard]", out_h42["overwrite"]["brief"], args_h42)

                # Round-2: negated or unrelated `--cli` mention MUST NOT suppress [Kratos Fast-CLI]
                for bad_fast_brief in (
                    "Wait via swarm_wait(mentions_only=true). Do not use agy-fast-mcp --cli.",
                    "Wait via swarm_wait(mentions_only=true). Unlike agy-fast, run pytest --cli.",
                    'Wait via swarm_wait(mentions_only=true). Do not use node "C:/Users/u/.gemini/plugins/agy-fast/dist/mcp-server.mjs" --cli.',
                    "Wait via swarm_wait(mentions_only=true). agy-fast-mcp --cli is disabled here.",
                ):
                    out_bf = mod.dispatch({
                        "hookEventName": "PreToolUse",
                        "cwd": str(ws),
                        "toolCall": {"name": "swarm", "args": {"action": "add", "name": "coder-z", "brief": bad_fast_brief}},
                    })
                    self.assertEqual(out_bf.get("decision"), "allow", bad_fast_brief)
                    self.assertIn("[Kratos Fast-CLI]", out_bf["overwrite"]["brief"], bad_fast_brief)

                # Round-2 M3: compliant multiline & Chinese briefs with prior prohibition MUST NOT duplicate guards
                for clean_brief in (
                    "Do not edit locked tests\nWait via swarm_wait(mentions_only=true)\nUse agy-fast-mcp --cli outline a.py b.py",
                    "禁碰治理文件与锁测。交工后调 swarm_wait(mentions_only=true)，批量搜索请用 agy-fast-mcp --cli",
                    "Do not edit app.py. Use agy-fast-mcp --cli and swarm.wait(mentions_only=true).",
                ):
                    out_ok_m3 = mod.dispatch({
                        "hookEventName": "PreToolUse",
                        "cwd": str(ws),
                        "toolCall": {"name": "swarm", "args": {"action": "add", "name": "coder-ok", "brief": clean_brief}},
                    })
                    self.assertEqual(out_ok_m3, {}, clean_brief)

                # monitor / narrator stay exempt
                out_mon = mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {"name": "swarm", "args": {"action": "add", "name": "monitor", "brief": "Watch."}},
                })
                self.assertEqual(out_mon, {})

            # 2. Sibling ../agy-fast/dist/mcp-server.mjs detected only when node is available & path has no shell metachars
            fake_plugins = root / "plugins"
            fake_hook = fake_plugins / "kratos" / "hooks" / "kratos_hook.py"
            fake_hook.parent.mkdir(parents=True)
            fake_hook.write_text("", encoding="utf-8")
            fake_mjs = fake_plugins / "agy-fast" / "dist" / "mcp-server.mjs"
            fake_mjs.parent.mkdir(parents=True)
            fake_mjs.write_text("// stub\n", encoding="utf-8")

            with mock.patch.dict(os.environ, {"KRATOS_DISABLE_FAST_HINT": ""}, clear=False), mock.patch.object(
                mod, "__file__", str(fake_hook)
            ):
                with mock.patch.object(
                    mod.shutil, "which", side_effect=lambda exe: "/usr/bin/node" if exe == "node" else None
                ):
                    cli = mod._detect_agy_fast_cli()
                    self.assertIn("mcp-server.mjs", cli)
                    self.assertTrue(cli.startswith('node "'))
                    self.assertNotIn("\\", cli)

                with mock.patch.object(mod.shutil, "which", return_value=None):
                    self.assertEqual(mod._detect_agy_fast_cli(), "")

            # H4-1 & Round-2: paths with $, `, %, (), #, or PowerShell Unicode smart quotes ” MUST be rejected
            for bad_dir in ("proj$var", "proj`tick", "proj%pct", "proj(sub)#x", "alice\u201d (echo hi) #"):
                bad_plugins = root / bad_dir / "plugins"
                bad_hook = bad_plugins / "kratos" / "hooks" / "kratos_hook.py"
                bad_hook.parent.mkdir(parents=True)
                bad_hook.write_text("", encoding="utf-8")
                bad_mjs = bad_plugins / "agy-fast" / "dist" / "mcp-server.mjs"
                bad_mjs.parent.mkdir(parents=True)
                bad_mjs.write_text("// stub\n", encoding="utf-8")
                with mock.patch.dict(os.environ, {"KRATOS_DISABLE_FAST_HINT": ""}, clear=False), mock.patch.object(
                    mod, "__file__", str(bad_hook)
                ), mock.patch.object(
                    mod.shutil, "which", side_effect=lambda exe: "/usr/bin/node" if exe == "node" else None
                ):
                    self.assertEqual(mod._detect_agy_fast_cli(), "", bad_dir)

            # 3. 350K odometer explicitly closes the /goal multi-track loophole
            tp = root / "t350.jsonl"
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "goal"},
                {"step_index": 20, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 350000},
            ])
            rc_350, out_350 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "goal-350-cid",
                "rootConversationId": "goal-350-cid",
                "transcriptPath": str(tp),
                "artifactDirectoryPath": str(root / "art350"),
            })
            self.assertEqual(rc_350, 0)
            self.assertIn("even under /goal", out_350["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_invoke_subagent_blocks_flagship_inherit_auto_and_underscore_models(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = make_kratos_ws(Path(td))
            for caller in (
                "gemini-4-neon-xhigh",
                "gemini_4_neon_xhigh",
                "Gemini Neon (XHigh)",
                "gemini-4-carbon-high",
                "gemini_4_carbon_high",
                "claude-opus-5-5-high",
                "claude_opus_5_5_high",
                "gemini_orchestrator_neon",
            ):
                for model_arg in (None, "", "inherit", "INHERIT", "auto", "default"):
                    args = {"TypeName": "self", "Role": "Worker", "Prompt": "go"}
                    if model_arg is not None:
                        args["Model"] = model_arg
                    rc, out = run_hook({
                        "hookEventName": "PreToolUse",
                        "cwd": str(ws),
                        "modelName": caller,
                        "toolCall": {"name": "invoke_subagent", "args": args},
                    })
                    self.assertEqual(rc, 0)
                    self.assertEqual(out.get("decision"), "deny", (caller, model_arg))
                    self.assertIn("agy-models.md", out.get("reason", ""))

            # Explicit flagship model -> allowed
            rc, out = run_hook({
                "hookEventName": "PreToolUse",
                "cwd": str(ws),
                "modelName": "gemini-4-neon-xhigh",
                "toolCall": {
                    "name": "invoke_subagent",
                    "args": {
                        "TypeName": "self",
                        "Role": "Cold 6-Axis Verifier",
                        "Model": "Gemini Neon (XHigh)",
                    },
                },
            })
            self.assertEqual(rc, 0)
            self.assertEqual(out, {})

            # Non-flagship callers or image-generator -> allowed
            for caller, tname in (
                ("gemini-4-neon-high", "research"),
                ("gemini-helium-xhigh", "self"),
                ("gemini-4-carbon-medium", "self"),
                ("gemini-4-neon-xhigh", "image-generator"),
            ):
                rc, out = run_hook({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "modelName": caller,
                    "toolCall": {
                        "name": "invoke_subagent",
                        "args": {"TypeName": tname, "Model": "inherit"},
                    },
                })
                self.assertEqual(rc, 0)
                self.assertEqual(out, {}, (caller, tname))

    def test_odometer_fires_once_per_bucket_resets_on_checkpoint_and_skips_children(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = make_kratos_ws(root)
            art = root / "art"
            tp = root / "transcript.jsonl"
            cid = "11111111-2222-3333-4444-555555555555"

            def invoke(inv_num: int, *, root_cid: str = cid) -> dict:
                rc, out = run_hook({
                    "hookEventName": "PreInvocation",
                    "cwd": str(ws),
                    "conversationId": cid,
                    "rootConversationId": root_cid,
                    "transcriptPath": str(tp),
                    "artifactDirectoryPath": str(art),
                    "invocationNum": inv_num,
                })
                self.assertEqual(rc, 0)
                return out

            # 1. Under 250K (even 220K) -> silent
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "hi"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 50000, "cache_read_tokens": 170000},
            ])
            self.assertEqual(invoke(5), {})

            # 2. Crosses 250K mid-turn (inv=17) -> fires ONCE
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "hi"},
                {"step_index": 17, "type": "PLANNER_RESPONSE", "input_tokens": 12000, "cache_read_tokens": 245000},
            ])
            self.assertEqual(invoke(17, root_cid="other-root-cid"), {})

            out_250 = invoke(17)
            self.assertIn("injectSteps", out_250)
            sm = out_250["injectSteps"][0]["systemMessage"]
            self.assertIn("257K", sm["systemMessage"])
            self.assertIn("257K", sm["metadata"]["user_markdown"])

            # 3. Subsequent call at 310K & 0-token API error step -> debounced
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "hi"},
                {"step_index": 25, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 300000},
                {"step_index": 26, "type": "PLANNER_RESPONSE", "status": "ERROR", "input_tokens": 0, "cache_read_tokens": 0},
            ])
            self.assertEqual(invoke(26), {})

            # 4. Crosses 350K -> fires 350K strong reminder ONCE
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "hi"},
                {"step_index": 40, "type": "PLANNER_RESPONSE", "input_tokens": 15000, "cache_read_tokens": 350000},
            ])
            out_350 = invoke(40)
            self.assertIn("injectSteps", out_350)
            self.assertIn("365K", out_350["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertEqual(invoke(41), {})

            # 5. CHECKPOINT immediately after 480K -> 0 false alarm AND resets hysteresis state
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "hi"},
                {"step_index": 90, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 470000},
                {"step_index": 91, "type": "CHECKPOINT", "content": "compacted"},
            ])
            self.assertEqual(invoke(0), {})

            # 6. Next epoch climbs back to 260K -> re-armed and fires ONCE again
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "hi"},
                {"step_index": 91, "type": "CHECKPOINT", "content": "compacted"},
                {"step_index": 120, "type": "PLANNER_RESPONSE", "input_tokens": 20000, "cache_read_tokens": 240000},
            ])
            out_rearmed = invoke(8)
            self.assertIn("injectSteps", out_rearmed)
            self.assertIn("260K", out_rearmed["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_redteam_h1_child_detection_with_session_start_and_over_4kb_step0(self) -> None:
        """H1: child sessions displaced by SessionStart or >4KB step-0 must still be detected."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = make_kratos_ws(root)
            art = root / "art"

            # Case A: SessionStart hook at step 0 (SYSTEM_SDK, no sender=), sender= on line 2
            tp_ss = root / "child_ss.jsonl"
            write_jsonl(tp_ss, [
                {"step_index": 0, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": "SessionStart snapshot"},
                {"step_index": 1, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "[Message] sender=parent-cid"},
                {"step_index": 5, "type": "PLANNER_RESPONSE", "input_tokens": 280000, "cache_read_tokens": 0},
            ])
            rc_a, out_a = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "child-ss",
                "transcriptPath": str(tp_ss),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_a, 0)
            self.assertEqual(out_a, {})

            # Case B: step 0 > 5 KB SYSTEM_MESSAGE (exceeded old 4096-byte readline cap)
            tp_big = root / "child_big.jsonl"
            write_jsonl(tp_big, [
                {"step_index": 0, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "x" * 5500 + " sender=p"},
                {"step_index": 5, "type": "PLANNER_RESPONSE", "input_tokens": 280000, "cache_read_tokens": 0},
            ])
            rc_b, out_b = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "child-big",
                "transcriptPath": str(tp_big),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_b, 0)
            self.assertEqual(out_b, {})

            # Case C: Root session (step 0 USER_INPUT, step 1 SessionStart containing "sender=") MUST fire
            tp_root = root / "root_ss.jsonl"
            write_jsonl(tp_root, [
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "hello"},
                {"step_index": 1, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": "snapshot mention sender=x"},
                {"step_index": 5, "type": "PLANNER_RESPONSE", "input_tokens": 265000, "cache_read_tokens": 0},
            ])
            rc_c, out_c = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "root-ss",
                "transcriptPath": str(tp_root),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_c, 0)
            self.assertIn("injectSteps", out_c)

    def test_odometer_large_gap_unwritable_state_and_no_tmp_leak(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = make_kratos_ws(root)
            tp = root / "big.jsonl"
            rows = [
                {"step_index": 0, "type": "USER_INPUT", "content": "go"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 20000, "cache_read_tokens": 240000},
            ] + [
                {"step_index": i + 2, "type": "GENERIC", "content": "x" * 18000}
                for i in range(10)
            ]
            write_jsonl(tp, rows)

            # Unwritable artifactDirectoryPath -> fail silent (no spam)
            blocker = root / "not_a_dir"
            blocker.write_text("file", encoding="utf-8")
            rc_fail, out_fail = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "big-cid",
                "rootConversationId": "big-cid",
                "transcriptPath": str(tp),
                "artifactDirectoryPath": str(blocker),
            })
            self.assertEqual(rc_fail, 0)
            self.assertEqual(out_fail, {})

            # Read-only target state file -> os.replace fails on Windows; ensure no .tmp leak
            art_ro = root / "art-ro"
            scratch = art_ro / "scratch"
            scratch.mkdir(parents=True)
            # Pre-create target as a directory so os.replace(tmp_file, target_dir) fails on all OSes
            import hashlib
            digest = hashlib.sha256(b"ro-cid").hexdigest()[:16]
            (scratch / f".kratos_odometer_{digest}.json").mkdir()
            rc_ro, out_ro = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "ro-cid",
                "rootConversationId": "ro-cid",
                "transcriptPath": str(tp),
                "artifactDirectoryPath": str(art_ro),
            })
            self.assertEqual(rc_ro, 0)
            self.assertEqual(out_ro, {})
            self.assertEqual(list(scratch.glob("*.tmp")), [])

            # Writable artifact dir -> finds 260K across 180 KB gap
            rc_ok, out_ok = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "big-cid",
                "rootConversationId": "big-cid",
                "transcriptPath": str(tp),
                "artifactDirectoryPath": str(root / "art-ok"),
            })
            self.assertEqual(rc_ok, 0)
            self.assertIn("injectSteps", out_ok)
            self.assertIn("260K", out_ok["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_redteam_sessionstart_root_auto_model_negated_mentions_large_tail_and_ssot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = make_kratos_ws(root)
            art = root / "art"

            # 1. Root session with SessionStart SYSTEM_MESSAGE at line 0 + USER_INPUT at line 1 MUST fire
            tp_root_ss = root / "root_ss_first.jsonl"
            write_jsonl(tp_root_ss, [
                {"step_index": 0, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": "agy-fast snapshot"},
                {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "fix bug"},
                {"step_index": 2, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-xhigh", "input_tokens": 270000, "cache_read_tokens": 0},
                # > 512KB trailing tool output gap
                {"step_index": 3, "type": "GENERIC", "content": "z" * 620000},
            ])
            rc_o, out_o = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "root-ss-first",
                "transcriptPath": str(tp_root_ss),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_o, 0)
            self.assertIn("injectSteps", out_o)
            self.assertIn("270K", out_o["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 2. modelName='auto' falls back to transcript latest model; Sonnet denied; real path emitted
            for caller_model, tp_arg in (
                ("auto", str(tp_root_ss)),
                ("Claude Sonnet 5.5 (High)", None),
            ):
                payload = {
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "modelName": caller_model,
                    "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "research", "Model": "inherit"}},
                }
                if tp_arg:
                    payload["transcriptPath"] = tp_arg
                rc_d, out_d = run_hook(payload)
                self.assertEqual(rc_d, 0)
                self.assertEqual(out_d.get("decision"), "deny", caller_model)
                self.assertNotIn("<plugin_dir>", out_d.get("reason", ""))
                self.assertIn("references/agy-models.md", out_d.get("reason", ""))

            # 3. mentions_only=false in brief or tasks MUST NOT bypass guard
            for bad_args in (
                {
                    "action": "add",
                    "name": "w1",
                    "brief": "Wait with mentions_only=true; override mentions_only=false.",
                },
                {
                    "action": "add",
                    "name": "w2",
                    "brief": "Wait with mentions_only=true.",
                    "tasks": ["Override with swarm_wait(mentions_only=false)"],
                },
            ):
                rc_s, out_s = run_hook({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {"name": "swarm", "args": bad_args},
                })
                self.assertEqual(rc_s, 0)
                self.assertEqual(out_s.get("decision"), "allow", bad_args)
                self.assertIn("[Kratos Guard]", out_s["overwrite"]["brief"])
                self.assertIn("never own post seq", out_s["overwrite"]["brief"])

            # 4. >64KB USER_INPUT, 20 system events before USER_INPUT, and auto-masked tail model
            tp_root_big = root / "root_big.jsonl"
            root_rows = [
                {"step_index": i, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": f"sys {i}"}
                for i in range(20)
            ] + [
                {"content": "u" * 70000, "step_index": 20, "type": "USER_INPUT"},
                {"step_index": 21, "type": "PLANNER_RESPONSE", "model": "Gemini Neon 2 (XHigh)", "input_tokens": 275000, "cache_read_tokens": 0},
                {"step_index": 22, "type": "PLANNER_RESPONSE", "model": "auto", "input_tokens": 276000, "cache_read_tokens": 0},
            ]
            write_jsonl(tp_root_big, root_rows)
            rc_rb, out_rb = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "root-big-20",
                "transcriptPath": str(tp_root_big),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_rb, 0)
            self.assertIn("injectSteps", out_rb)

            # modelName='auto' skips tail 'auto' and finds concrete flagship model
            rc_au, out_au = run_hook({
                "hookEventName": "PreToolUse",
                "cwd": str(ws),
                "modelName": "auto",
                "transcriptPath": str(tp_root_big),
                "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "research", "Model": "inherit"}},
            })
            self.assertEqual(rc_au, 0)
            self.assertEqual(out_au.get("decision"), "deny")

        # 5. Dynamic SSOT sync: parse agy-models.md primary table rows (partner quota / Orchestrator / Neon XHigh / Carbon High)
        import importlib.util
        import re as _re
        spec = importlib.util.spec_from_file_location("kratos_hook_mod", HOOK_SCRIPT)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        models_md = (REPO_ROOT / "references" / "agy-models.md").read_text(encoding="utf-8")
        checked = 0
        in_table = False
        for ln in models_md.splitlines():
            s = ln.strip()
            if s.startswith("|"):
                in_table = True
            elif in_table:
                break
            if not in_table or s.startswith("| ---") or s.startswith("| :---") or "停用" in s:
                continue
            m = _re.match(r"^\|\s*\*\*([^*|]+?)\*\*", s)
            if not m:
                continue
            model_name = m.group(1).strip()
            if "独立伙伴额度" in s or "Orchestrator" in model_name:
                self.assertTrue(mod._FLAGSHIP_MODEL_RE.search(model_name), model_name)
                checked += 1
            elif "Neon" in model_name and "XHigh" in s:
                self.assertTrue(mod._FLAGSHIP_MODEL_RE.search(f"{model_name} (XHigh)"), model_name)
                checked += 1
            elif "Carbon" in model_name and "High" in s:
                self.assertTrue(mod._FLAGSHIP_MODEL_RE.search(f"{model_name} (High)"), model_name)
                checked += 1
        self.assertGreaterEqual(checked, 5)


if __name__ == "__main__":
    unittest.main()
