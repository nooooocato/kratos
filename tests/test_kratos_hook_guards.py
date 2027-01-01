#!/usr/bin/env python3
"""Unit & red-team tests for Kratos PreToolUse guards, hooks.json, and agy-models SSOT."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re as _re
import tempfile
import time
import unittest
from unittest import mock

from hook_fixture import HOOKS_JSON, REPO_ROOT, load_hook_module, make_kratos_ws, run_hook, write_jsonl


class KratosHookGuardTests(unittest.TestCase):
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
                {"step_index": 0, "type": "USER_INPUT", "content": '修"bug"'},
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
        mod = load_hook_module("kratos_hook_swarm_mod")
        with tempfile.TemporaryDirectory() as td:
            ws = make_kratos_ws(Path(td))
            # Real `-B -S` subprocess smoke test: missing mentions_only -> overwritten with Guard + Star
            rc, out = run_hook({
                "hookEventName": "PreToolUse",
                "cwd": str(ws),
                "toolCall": {
                    "name": "swarm",
                    "args": {
                        "action": "add",
                        "name": "coder-1",
                        "model": "Gemini Helium (High)",
                        "brief": "Implement shard A in src/a.py.",
                    },
                },
            })
            self.assertEqual(rc, 0)
            self.assertEqual(out["decision"], "allow")
            self.assertIn("mentions_only=true", out["overwrite"]["brief"])
            self.assertIn("[Kratos Star]", out["overwrite"]["brief"])
            self.assertIn("[Kratos Stop-Loss]", out["overwrite"]["brief"])

            # Pure-logic matrix via mod.dispatch() (M2: mentions_only=false, benign monitor-like names, sharded tasks)
            for args in (
                {"action": "add", "name": "coder-2", "model": "Gemini Helium (High)", "brief": "Use swarm_wait(mentions_only=false)."},
                {"action": "add", "name": "monitor-service", "model": "Gemini Helium (High)", "brief": "Fix monitor service bug."},
                {"action": "add", "name": "perf-monitor", "model": "Gemini Helium (High)", "brief": "Profile perf monitor."},
                {"action": "add", "name": "monitor_api", "model": "Gemini Helium (High)", "brief": "Update monitor API."},
                {"action": "add", "name": "coder", "model": "Gemini Helium (High)", "tasks": ["Shard A", "Shard B"]},
            ):
                out_m = mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {"name": "swarm", "args": args},
                })
                self.assertEqual(out_m.get("decision"), "allow", args)
                self.assertIn("mentions_only=true", out_m["overwrite"]["brief"], args)
                self.assertIn("[Kratos Star]", out_m["overwrite"]["brief"], args)
                self.assertIn("[Kratos Stop-Loss]", out_m["overwrite"]["brief"], args)

            # L222 regression: compliant mentions_only=true WITHOUT peer-mention/stop-loss STILL injects both
            with mock.patch.dict(os.environ, {"KRATOS_DISABLE_FAST_HINT": "1"}, clear=False):
                out_star = mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {
                        "name": "swarm",
                        "args": {
                            "action": "add",
                            "name": "coder-star",
                            "model": "Gemini Helium (High)",
                            "brief": "Wait with swarm_wait(mentions_only=true).",
                        },
                    },
                })
                self.assertEqual(out_star.get("decision"), "allow")
                self.assertNotIn("[Kratos Guard]", out_star["overwrite"]["brief"])
                self.assertIn("[Kratos Star]", out_star["overwrite"]["brief"])
                self.assertIn("[Kratos Stop-Loss]", out_star["overwrite"]["brief"])

                # Compliant mentions_only=true + star-topology + [Kratos Stop-Loss] / non-add / narrator(-N) -> {}
                for extra in (
                    {
                        "action": "add",
                        "name": "coder-3",
                        "model": "Gemini Helium (High)",
                        "brief": "Wait with swarm_wait(mentions_only=true). Never @peer or @all. [Kratos Stop-Loss] 2-Fix -> BLOCKED.",
                    },
                    {
                        "action": "add",
                        "name": "coder-4",
                        "model": "Gemini Helium (High)",
                        "brief": "Pass mentions_only: true. 禁 @ 他席。[Kratos Stop-Loss] 同错连卡 2 轮即停报 BLOCKED。",
                    },
                    {"action": "status"},
                    {"action": "kill", "name": "coder-1"},
                    {"action": "add", "name": "narrator", "brief": "Update overview."},
                    {"action": "add", "name": "narrator-2", "brief": "Update overview."},
                ):
                    out3 = mod.dispatch({
                        "hookEventName": "PreToolUse",
                        "cwd": str(ws),
                        "toolCall": {"name": "swarm", "args": extra},
                    })
                    self.assertEqual(out3, {}, extra)

                # Retired monitor variants are HARD-DENIED even with explicit model or fork (overrides built-in swarm_monitor)
                for mon_args in (
                    {"action": "add", "name": "monitor", "brief": "Run timer."},
                    {"action": "add", "name": "monitor-1", "brief": "Run timer."},
                    {"action": "add", "name": "monitor_1", "model": "Gemini Helium (High)", "brief": "Run timer."},
                    {"action": "add", "name": "monitor1", "model": "Gemini Helium (High)", "brief": "Run timer."},
                    {"action": "add", "name": "swarm_monitor", "model": "Gemini Helium (High)", "brief": "Run timer."},
                    {"action": "add", "name": "swarm-monitor", "model": "Gemini Helium (High)", "brief": "Run timer."},
                    {"action": "add", "name": "MONITOR", "model": "Gemini Helium (High)", "brief": "Run timer."},
                    {"action": "add", "name": "monitor-2", "fork": "coordinator", "brief": "Run timer."},
                ):
                    out_mon = mod.dispatch({
                        "hookEventName": "PreToolUse",
                        "cwd": str(ws),
                        "toolCall": {"name": "swarm", "args": mon_args},
                    })
                    self.assertEqual(out_mon.get("decision"), "deny", mon_args)
                    self.assertIn("retired", out_mon.get("reason", "").lower(), mon_args)

    def test_swarm_add_fast_cli_detection_dedup_exempt_and_390k_gentle_root_odometer(self) -> None:
        mod = load_hook_module("kratos_hook_fast_mod")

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
                    "toolCall": {
                        "name": "swarm",
                        "args": {"action": "add", "name": "coder-a", "model": "Gemini Helium (High)", "brief": "Do X."},
                    },
                })
                self.assertEqual(out_both["decision"], "allow")
                self.assertIn("[Kratos Guard]", out_both["overwrite"]["brief"])
                self.assertIn("[Kratos Star]", out_both["overwrite"]["brief"])
                self.assertIn("[Kratos Stop-Loss]", out_both["overwrite"]["brief"])
                self.assertIn("[Kratos Fast-CLI]", out_both["overwrite"]["brief"])
                self.assertIn("agy-fast-mcp --cli", out_both["overwrite"]["brief"])
                self.assertIn("search --path <dir> --text <q>", out_both["overwrite"]["brief"])

                out_fast_only = mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {
                        "name": "swarm",
                        "args": {
                            "action": "add",
                            "name": "coder-b",
                            "model": "Gemini Helium (High)",
                            "brief": "Use swarm_wait(mentions_only=true). Never @peer. [Kratos Stop-Loss] 2-Fix -> BLOCKED.",
                        },
                    },
                })
                self.assertEqual(out_fast_only["decision"], "allow")
                self.assertNotIn("[Kratos Guard]", out_fast_only["overwrite"]["brief"])
                self.assertNotIn("[Kratos Star]", out_fast_only["overwrite"]["brief"])
                self.assertEqual(out_fast_only["overwrite"]["brief"].count("[Kratos Stop-Loss]"), 1)
                self.assertIn("[Kratos Fast-CLI]", out_fast_only["overwrite"]["brief"])

                # Already mentions agy-fast --cli + mentions_only=true + star-topology + [Kratos Stop-Loss] -> untouched ({})
                out_dup = mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {
                        "name": "swarm",
                        "args": {
                            "action": "add",
                            "name": "coder-c",
                            "model": "Gemini Helium (High)",
                            "brief": "Use swarm_wait(mentions_only=true), never @peer, [Kratos Stop-Loss], and agy-fast-mcp --cli.",
                        },
                    },
                })
                self.assertEqual(out_dup, {})

                # Tasks mentioning agy-fast or brief mentioning agy-fast without --cli MUST NOT suppress Fast-CLI
                for args_h43 in (
                    {
                        "action": "add",
                        "name": "coder",
                        "model": "Gemini Helium (High)",
                        "brief": "Fix bugs. Wait via swarm_wait(mentions_only=true). Never @peer. [Kratos Stop-Loss].",
                        "tasks": ["Update agy-fast docs", "Fix auth.py"],
                    },
                    {
                        "action": "add",
                        "name": "coder-d",
                        "model": "Gemini Helium (High)",
                        "brief": "Fix agy-fast bug. Wait via swarm_wait(mentions_only=true). Never @peer. [Kratos Stop-Loss].",
                    },
                ):
                    out_h43 = mod.dispatch({
                        "hookEventName": "PreToolUse",
                        "cwd": str(ws),
                        "toolCall": {"name": "swarm", "args": args_h43},
                    })
                    self.assertEqual(out_h43.get("decision"), "allow", args_h43)
                    self.assertIn("[Kratos Fast-CLI]", out_h43["overwrite"]["brief"], args_h43)

                # Real-world dual-node false-positive regression: prior `NEVER ...` bullet MUST NOT
                # cause duplicate [Kratos Fast-CLI] when the next bullet explicitly passes agy-fast --cli!
                for real_brief in (
                    "Read AGENTS.md first (Clean-Room rule: NEVER touch external historical repos).\n"
                    'Use `node "C:/Users/Kero/.gemini/config/plugins/agy-fast/dist/mcp-server.mjs" --cli`.\n'
                    "Wait via swarm_wait(mentions_only=true). Never @peer. [Kratos Stop-Loss].",
                    "Use run-gradle.mjs (never concurrent Gradle processes).\n"
                    "- Use agy-fast-mcp --cli search --path src.\n"
                    "- Wait via swarm_wait(mentions_only=true). 禁 @ 他席。[Kratos Stop-Loss]。",
                    "Do not edit locked tests\nWait via swarm_wait(mentions_only=true)\nNever @peer\n[Kratos Stop-Loss]\nUse agy-fast-mcp --cli outline a.py b.py",
                ):
                    out_real = mod.dispatch({
                        "hookEventName": "PreToolUse",
                        "cwd": str(ws),
                        "toolCall": {
                            "name": "swarm",
                            "args": {"action": "add", "name": "coder-ok", "model": "Gemini Helium (High)", "brief": real_brief},
                        },
                    })
                    self.assertEqual(out_real, {}, real_brief)

                # narrator stays exempt
                out_nar = mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {"name": "swarm", "args": {"action": "add", "name": "narrator", "brief": "Overview."}},
                })
                self.assertEqual(out_nar, {})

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

            # Windows 8.3 short paths (e.g. GitHub Actions `C:/Users/RUNNER~1/...`) contain `~` and are literal inside quotes
            short_plugins = root / "RUNNER~1" / "plugins"
            short_hook = short_plugins / "kratos" / "hooks" / "kratos_hook.py"
            short_hook.parent.mkdir(parents=True)
            short_hook.write_text("", encoding="utf-8")
            short_mjs = short_plugins / "agy-fast" / "dist" / "mcp-server.mjs"
            short_mjs.parent.mkdir(parents=True)
            short_mjs.write_text("// stub\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"KRATOS_DISABLE_FAST_HINT": ""}, clear=False), mock.patch.object(
                mod, "__file__", str(short_hook)
            ), mock.patch.object(
                mod.shutil, "which", side_effect=lambda exe: "/usr/bin/node" if exe == "node" else None
            ):
                short_cli = mod._detect_agy_fast_cli()
                self.assertIn("RUNNER~1", short_cli)
                self.assertIn("mcp-server.mjs", short_cli)
                self.assertTrue(short_cli.startswith('node "'))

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

            # 3. High-context Root odometer stays strictly gentle (never halts /goal or active waves)
            tp = root / "t390.jsonl"
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "goal"},
                {"step_index": 20, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 380000},
            ])
            rc_390, out_390 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "goal-390-cid",
                "rootConversationId": "goal-390-cid",
                "transcriptPath": str(tp),
                "artifactDirectoryPath": str(root / "art390"),
            })
            self.assertEqual(rc_390, 0)
            sm_390 = out_390["injectSteps"][0]["systemMessage"]
            sys_txt = sm_390["systemMessage"]
            self.assertIn("Telemetry", sys_txt)
            self.assertIn("Continue normally", sys_txt)
            for forbidden in ("CRITICAL", "STOP", "/compact", "500K", "hand off", "remind the user", "even under /goal"):
                self.assertNotIn(forbidden, sys_txt)
            self.assertIn("390K", sm_390["metadata"]["user_markdown"])
            self.assertIn("/compact", sm_390["metadata"]["user_markdown"])

    def test_explicit_model_blacklist_fork_and_swarm_model_switch_guards(self) -> None:
        mod = load_hook_module("kratos_hook_subagent_mod")
        with tempfile.TemporaryDirectory() as td:
            ws = make_kratos_ws(Path(td))
            # Real `-B -S` subprocess smoke for deny + allow on invoke_subagent
            rc_deny, out_deny = run_hook({
                "hookEventName": "PreToolUse",
                "cwd": str(ws),
                "modelName": "gemini-4-neon-high",
                "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "research", "Role": "R", "Prompt": "go", "Model": "inherit"}},
            })
            self.assertEqual(rc_deny, 0)
            self.assertEqual(out_deny.get("decision"), "deny")
            self.assertIn("agy-models.md", out_deny.get("reason", ""))

            rc_ok, out_ok = run_hook({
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
            self.assertEqual(rc_ok, 0)
            self.assertEqual(out_ok, {})

            # Any caller model (even Neon High / Helium / auto) MUST pass explicit Model on invoke_subagent & swarm add|model
            for caller in ("gemini-4-neon-xhigh", "gemini-4-neon-high", "gemini-helium-high", "auto", ""):
                for bad_model in (None, "", "inherit", "INHERIT", "auto", "default"):
                    sub_args = {"TypeName": "research", "Role": "W", "Prompt": "go"}
                    if bad_model is not None:
                        sub_args["Model"] = bad_model
                    out_sub = mod.dispatch({
                        "hookEventName": "PreToolUse",
                        "cwd": str(ws),
                        "modelName": caller,
                        "toolCall": {"name": "invoke_subagent", "args": sub_args},
                    })
                    self.assertEqual(out_sub.get("decision"), "deny", ("sub", caller, bad_model))

                    for sw_act in ("add", "model"):
                        sw_args = {"action": sw_act, "name": "coder-1", "brief": "Do X."}
                        if bad_model is not None:
                            sw_args["model"] = bad_model
                        out_sw = mod.dispatch({
                            "hookEventName": "PreToolUse",
                            "cwd": str(ws),
                            "modelName": caller,
                            "toolCall": {"name": "swarm", "args": sw_args},
                        })
                        self.assertEqual(out_sw.get("decision"), "deny", (sw_act, caller, bad_model))

            # Blocked literal blacklist (Hydrogen / Orchestrator / Neon·Helium·Carbon Low / Helium Medium) denied across all tool paths
            for blocked in (
                "Gemini Hydrogen (High)",
                "gemini-4-hydrogen-high",
                "Orchestrator (Neon)",
                "gemini-pro-orchestrator",
                "Gemini Carbon (Low)",
                "gemini-4-carbon-low",
                "gemini_4_carbon_low",
                "carbon_low",
                "Carbon4Low",
                "Carbon\nLow",
                "Gemini Neon (Low)",
                "gemini-4-neon-low",
                "Gemini Helium (Low)",
                "gemini-helium-low",
                "Gemini Helium (Medium)",
                "Gemini Helium (Med)",
                "gemini-4-helium-tiered-medium",
                "gemini-4-helium-experimental-preview-medium",
                "Gemini Helium" + " " * 25 + "(Low)",
                "low-helium",
                "Claude Sonnet 5.5 (Low)",
                "Claude Sonnet 5.5 (Medium)",
                "Claude Opus 5.5 (Low)",
            ):
                for tc in (
                    {"name": "invoke_subagent", "args": {"TypeName": "self", "Model": blocked}},
                    {"name": "swarm", "args": {"action": "add", "name": "w1", "model": blocked, "brief": "Do X."}},
                    {"name": "swarm", "args": {"action": "add", "name": "w1", "fork": "coordinator", "model": blocked, "brief": "Do X."}},
                    {"name": "swarm", "args": {"action": "add", "name": "narrator", "model": blocked, "brief": "Overview."}},
                    {"name": "swarm", "args": {"action": "model", "name": "w1", "model": blocked}},
                    {"name": "swarm", "args": {"action": "model", "name": "narrator", "model": blocked}},
                ):
                    out_b = mod.dispatch({"hookEventName": "PreToolUse", "cwd": str(ws), "toolCall": tc})
                    self.assertEqual(out_b.get("decision"), "deny", (blocked, tc))

            # P1 regressions: fork/narrator explicit empty/alias denied; narrator action=model missing model denied; non-string model denied
            for bad_tc in (
                {"name": "swarm", "args": {"action": "add", "name": "w1", "fork": "coordinator", "model": "inherit", "brief": "Do X."}},
                {"name": "swarm", "args": {"action": "add", "name": "w1", "fork": "coordinator", "model": "auto", "brief": "Do X."}},
                {"name": "swarm", "args": {"action": "add", "name": "w1", "fork": "coordinator", "model": "   ", "brief": "Do X."}},
                {"name": "swarm", "args": {"action": "add", "name": "narrator", "model": "inherit", "brief": "Overview."}},
                {"name": "swarm", "args": {"action": "add", "name": "narrator-9", "model": "", "brief": "Overview."}},
                {"name": "swarm", "args": {"action": "model", "name": "narrator"}},
                {"name": "invoke_subagent", "args": {"TypeName": "self", "Model": False}},
                {"name": "invoke_subagent", "args": {"TypeName": "self", "Model": 0}},
                {"name": "invoke_subagent", "args": {"TypeName": "self", "Model": ["inherit"]}},
                {"name": "swarm", "args": {"action": "model", "name": "w1", "model": []}},
            ):
                out_bad = mod.dispatch({"hookEventName": "PreToolUse", "cwd": str(ws), "toolCall": bad_tc})
                self.assertEqual(out_bad.get("decision"), "deny", bad_tc)

            # Star-topology positive-dedup check: brief without star phrase injects [Kratos Star]; Chinese 禁止 @ 他席 + [Kratos Stop-Loss] stays clean
            with mock.patch.dict(os.environ, {"KRATOS_DISABLE_FAST_HINT": "1"}, clear=False):
                for missing_star in (
                    {"action": "add", "name": "w1", "model": "Gemini Helium (High)", "brief": "Wait via swarm_wait(mentions_only=true). Never @coordinator; talk to peers."},
                    {"action": "add", "name": "w1", "model": "Gemini Helium (High)", "brief": "Wait via swarm_wait(mentions_only=true). Do not mention peer review in commits."},
                ):
                    out_bp = mod.dispatch({"hookEventName": "PreToolUse", "cwd": str(ws), "toolCall": {"name": "swarm", "args": missing_star}})
                    self.assertEqual(out_bp.get("decision"), "allow", missing_star)
                    self.assertIn("[Kratos Star]", out_bp["overwrite"]["brief"], missing_star)
                    self.assertIn("[Kratos Stop-Loss]", out_bp["overwrite"]["brief"], missing_star)

                out_zh = mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {
                        "name": "swarm",
                        "args": {"action": "add", "name": "w1", "model": "Gemini Helium (High)", "brief": "Wait via swarm_wait(mentions_only=true). 禁止 @ 他席或 @all。[Kratos Stop-Loss] 同错连卡 2 轮即停报 BLOCKED。"},
                    },
                })
                self.assertEqual(out_zh, {})

            # Short/ambiguous aliases (flash/flash_lite/pro/fast/lite/sonnet/opus) MUST be denied on non-browser tools & swarm
            for short_alias in (
                "flash",
                "flash_lite",
                "flash-lite",
                "flash lite",
                "gemini-flash",
                "gemini  flash",
                "Gemini (Flash)",
                "gemini-2.5-flash",
                "gemini-2.0-flash-lite",
                "gemini-flash-lite",
                "gemini-pro",
                "gemini-2.5-pro",
                "pro",
                "fast",
                "lite",
                "sonnet",
                "opus",
                "haiku",
                "claude-sonnet",
                "claude-3-5-sonnet",
                "Claude Sonnet 5.5",
                "claude-sonnet-5.5",
                "claude-opus",
                "claude-haiku",
                "gemini",
                "claude",
                "helium",
                "Gemini Helium",
                "Gemini 4 Helium",
                "gemini-4-helium",
                "Gemini Helium (Default)",
            ):
                for tc in (
                    {"name": "invoke_subagent", "args": {"TypeName": "self", "Model": short_alias}},
                    {"name": "invoke_subagent", "args": {"TypeName": "research", "Model": short_alias}},
                    {"name": "swarm", "args": {"action": "add", "name": "w1", "model": short_alias, "brief": "Do X."}},
                    {"name": "swarm", "args": {"action": "add", "name": "w1", "fork": "coordinator", "model": short_alias, "brief": "Do X."}},
                    {"name": "swarm", "args": {"action": "add", "name": "narrator", "model": short_alias, "brief": "Overview."}},
                    {"name": "swarm", "args": {"action": "model", "name": "w1", "model": short_alias}},
                ):
                    out_sa = mod.dispatch({"hookEventName": "PreToolUse", "cwd": str(ws), "toolCall": tc})
                    self.assertEqual(out_sa.get("decision"), "deny", (short_alias, tc))

            # Red-team R2: 140KB model string must be rejected in linear time (no ReDoS)
            t0 = time.monotonic()
            out_huge = mod.dispatch({
                "hookEventName": "PreToolUse",
                "cwd": str(ws),
                "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "self", "Model": "helium " * 20000}},
            })
            self.assertEqual(out_huge.get("decision"), "deny")
            self.assertLess(time.monotonic() - t0, 1.0)
            t1 = time.monotonic()
            self.assertIsNone(mod._BLOCKED_MODEL_RE.search("helium " * 20000))
            self.assertLess(time.monotonic() - t1, 1.0)

            # browser subagent exempts ONLY exact host default `flash` (and still allows explicit tiers, blocks aliases/banned tiers)
            self.assertEqual(
                mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "browser", "Model": "flash"}},
                }),
                {},
            )
            self.assertEqual(
                mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "browser", "Model": "Gemini Helium (High)"}},
                }),
                {},
            )
            for bad_browser in (None, "", "inherit", "pro", "flash_lite", "fast"):
                b_args = {"TypeName": "browser"}
                if bad_browser is not None:
                    b_args["Model"] = bad_browser
                out_bb = mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {"name": "invoke_subagent", "args": b_args},
                })
                self.assertEqual(out_bb.get("decision"), "deny", bad_browser)
                self.assertIn('Model="flash"', out_bb.get("reason", ""), bad_browser)
            for banned_browser in ("Gemini Hydrogen (High)", "Gemini Helium (Medium)", "Gemini Neon (Low)"):
                out_bn = mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "browser", "Model": banned_browser}},
                })
                self.assertEqual(out_bn.get("decision"), "deny", banned_browser)

            # Allowed explicit tiers (incl. Neon Medium/High/XHigh, Helium High/XHigh, Carbon Medium/High, Claude High) pass
            for allowed in (
                "Gemini Helium (High)",
                "Gemini Helium (XHigh)",
                "Gemini Neon (Medium)",
                "Gemini Neon (High)",
                "Gemini Neon (XHigh)",
                "Gemini Carbon (Medium)",
                "Gemini Carbon (High)",
                "Claude Sonnet 5.5 (High)",
                "Claude Opus 5.5 (Medium)",
                "Claude Opus 5.5 (High)",
            ):
                self.assertEqual(
                    mod.dispatch({
                        "hookEventName": "PreToolUse",
                        "cwd": str(ws),
                        "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "self", "Model": allowed}},
                    }),
                    {},
                    allowed,
                )
                self.assertEqual(
                    mod.dispatch({
                        "hookEventName": "PreToolUse",
                        "cwd": str(ws),
                        "toolCall": {"name": "swarm", "args": {"action": "model", "name": "w1", "model": allowed}},
                    }),
                    {},
                    allowed,
                )

            self.assertEqual(
                mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "image-generator", "Model": "inherit"}},
                }),
                {},
            )

            # fork exempts ONLY missing model (preserves KV cache) and STILL injects brief guards
            with mock.patch.dict(os.environ, {"KRATOS_DISABLE_FAST_HINT": "1"}, clear=False):
                out_fork = mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {
                        "name": "swarm",
                        "args": {"action": "add", "name": "w-fork", "fork": "coordinator", "brief": "Continue shard."},
                    },
                })
                self.assertEqual(out_fork.get("decision"), "allow")
                self.assertIn("[Kratos Guard]", out_fork["overwrite"]["brief"])
                self.assertIn("[Kratos Star]", out_fork["overwrite"]["brief"])
                self.assertIn("[Kratos Stop-Loss]", out_fork["overwrite"]["brief"])

    def test_swarm_wait_mechanical_watchdog_timer_guard(self) -> None:
        mod = load_hook_module("kratos_hook_timer_mod")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = make_kratos_ws(root)
            art = root / "art"
            base = {
                "hookEventName": "PreToolUse",
                "cwd": str(ws),
                "conversationId": "coord-24h-cid",
                "rootConversationId": "coord-24h-cid",
                "artifactDirectoryPath": str(art),
            }

            # 1. swarm_wait without armed one-shot timer is DENIED (including omitted/null args P2)
            for sw_tc in (
                {"name": "swarm_wait", "args": {"since": 0}},
                {"name": "swarm_wait", "args": None},
                {"name": "swarm_wait"},
            ):
                out_no_timer = mod.dispatch({**base, "toolCall": sw_tc})
                self.assertEqual(out_no_timer.get("decision"), "deny", sw_tc)
                self.assertIn("schedule(", out_no_timer.get("reason", ""), sw_tc)

            # 2. Invalid timers (cron, daemon, ExactTiming, MaxIterations, empty Prompt, float 600.5, bad condition/dur) NEVER arm swarm_wait
            for bad_sched in (
                {"CronExpression": "*/5 * * * *", "Prompt": "poll"},
                {"DurationSeconds": 600, "TimerCondition": "any", "IsDaemon": True, "Prompt": "bad"},
                {"DurationSeconds": 600, "TimerCondition": "any", "ExactTiming": True, "Prompt": "cron-only"},
                {"DurationSeconds": 600, "TimerCondition": "any", "MaxIterations": 1, "Prompt": "cron-only"},
                {"DurationSeconds": 600, "TimerCondition": "any", "Prompt": ""},
                {"DurationSeconds": 600, "TimerCondition": "any", "Prompt": "   "},
                {"DurationSeconds": 600, "TimerCondition": "any"},
                {"DurationSeconds": 600.5, "TimerCondition": "any", "Prompt": "non-int float"},
                {"DurationSeconds": "600", "TimerCondition": "any", "Prompt": "str dur"},
                {"DurationSeconds": 600, "TimerCondition": "never", "Prompt": "no cancel"},
                {"DurationSeconds": 600, "Prompt": "missing condition"},
                {"DurationSeconds": 30, "TimerCondition": "any", "Prompt": "too short"},
                {"DurationSeconds": 3600, "TimerCondition": "any", "Prompt": "too long"},
                {"DurationSeconds": True, "TimerCondition": "any", "Prompt": "bool"},
            ):
                self.assertEqual(mod.dispatch({**base, "toolCall": {"name": "schedule", "args": bad_sched}}), {}, bad_sched)
                out_still = mod.dispatch({**base, "toolCall": {"name": "swarm_wait", "args": {"since": 0}}})
                self.assertEqual(out_still.get("decision"), "deny", bad_sched)

            # 3. Valid one-shot schedule(600s, TimerCondition="any") arms EXACTLY ONE swarm_wait
            self.assertEqual(
                mod.dispatch({
                    **base,
                    "toolCall": {
                        "name": "schedule",
                        "args": {"DurationSeconds": 600, "TimerCondition": "any", "Prompt": "watchdog"},
                    },
                }),
                {},
            )
            self.assertEqual(mod.dispatch({**base, "toolCall": {"name": "swarm_wait", "args": {"since": 1}}}), {})
            # Second swarm_wait after consumption MUST re-arm (since TimerCondition="any" cancelled prior timer)
            out_second = mod.dispatch({**base, "toolCall": {"name": "swarm_wait", "args": {"since": 2}}})
            self.assertEqual(out_second.get("decision"), "deny")

            # 4. Expired timer OR stale armed_at (>300s old) MUST NOT allow swarm_wait
            for mutate in (
                lambda d: d.update({"expires_at": time.time() - 5}),
                lambda d: d.update({"armed_at": time.time() - 400, "expires_at": time.time() + 1000}),
            ):
                self.assertEqual(
                    mod.dispatch({
                        **base,
                        "toolCall": {
                            "name": "schedule",
                            "args": {"DurationSeconds": 600, "TimerCondition": "any", "Prompt": "watchdog"},
                        },
                    }),
                    {},
                )
                timer_file = Path(mod._swarm_timer_path(base))
                stale = json.loads(timer_file.read_text(encoding="utf-8"))
                mutate(stale)
                timer_file.write_text(json.dumps(stale), encoding="utf-8")
                self.assertEqual(mod.dispatch({**base, "toolCall": {"name": "swarm_wait", "args": {"since": 3}}}).get("decision"), "deny")

            # 5. Child sessions (explicit rootConversationId OR latched saved_role="child" without rootConversationId),
            #    missing session key, unwritable storage fail-open (P0), and opt-out env var pass cleanly
            child_payload = {**base, "conversationId": "worker-cid", "toolCall": {"name": "swarm_wait", "args": {"since": 0}}}
            self.assertEqual(mod.dispatch(child_payload), {})
            # P1: Post-compaction child without rootConversationId uses latched saved_role="child"
            latched_child = {
                "hookEventName": "PreToolUse",
                "cwd": str(ws),
                "conversationId": "latched-child-cid",
                "artifactDirectoryPath": str(art),
                "toolCall": {"name": "swarm_wait", "args": {"since": 0}},
            }
            st_key = mod._odometer._session_state_key(latched_child)
            st_path = mod._odometer._state_file_path(latched_child, st_key)
            mod._odometer._save_state(st_path, set(), "cp1", "child", 0, "")
            self.assertEqual(mod.dispatch(latched_child), {})
            # P0: Unusable storage (both primary & fallback unusable) fails OPEN instead of permanently bricking
            with mock.patch.object(mod, "_is_timer_path_usable", return_value=False), mock.patch.object(
                mod, "_load_swarm_timer", return_value=None
            ):
                self.assertEqual(mod.dispatch({**base, "toolCall": {"name": "swarm_wait", "args": {"since": 4}}}), {})
            no_key = {"hookEventName": "PreToolUse", "cwd": str(ws), "toolCall": {"name": "swarm_wait", "args": {"since": 0}}}
            self.assertEqual(mod.dispatch(no_key), {})
            with mock.patch.dict(os.environ, {"KRATOS_DISABLE_SWARM_TIMER_GUARD": "1"}, clear=False):
                self.assertEqual(mod.dispatch({**base, "toolCall": {"name": "swarm_wait", "args": {"since": 0}}}), {})

    def test_agy_models_ssot_matches_blocked_model_regex(self) -> None:
        mod = load_hook_module("kratos_hook_ssot_mod")
        models_md = (REPO_ROOT / "references" / "agy-models.md").read_text(encoding="utf-8")
        checked_blocked = 0
        for ln in models_md.splitlines():
            s = ln.strip()
            if not s.startswith("|") or s.startswith("| ---") or s.startswith("| :---"):
                continue
            m = _re.match(r"^\|\s*(?:~~)?\*\*([^*|]+?)\*\*", s)
            if not m:
                continue
            model_name = m.group(1).strip()
            if "停用" in s or "Orchestrator" in model_name:
                self.assertTrue(mod._BLOCKED_MODEL_RE.search(model_name), model_name)
                checked_blocked += 1
            elif "Carbon" in model_name:
                self.assertTrue(mod._BLOCKED_MODEL_RE.search(f"{model_name} (Low)"), model_name)
                self.assertFalse(mod._BLOCKED_MODEL_RE.search(f"{model_name} (Medium)"), model_name)
                self.assertFalse(mod._BLOCKED_MODEL_RE.search(f"{model_name} (High)"), model_name)
                checked_blocked += 1
            elif "Neon" in model_name:
                self.assertTrue(mod._BLOCKED_MODEL_RE.search(f"{model_name} (Low)"), model_name)
                self.assertFalse(mod._BLOCKED_MODEL_RE.search(f"{model_name} (Medium)"), model_name)
                self.assertFalse(mod._BLOCKED_MODEL_RE.search(f"{model_name} (High)"), model_name)
                self.assertFalse(mod._BLOCKED_MODEL_RE.search(f"{model_name} (XHigh)"), model_name)
                checked_blocked += 1
            elif "Helium" in model_name:
                self.assertTrue(mod._BLOCKED_MODEL_RE.search(f"{model_name} (Low)"), model_name)
                self.assertTrue(mod._BLOCKED_MODEL_RE.search(f"{model_name} (Medium)"), model_name)
                self.assertFalse(mod._BLOCKED_MODEL_RE.search(f"{model_name} (High)"), model_name)
                self.assertFalse(mod._BLOCKED_MODEL_RE.search(f"{model_name} (XHigh)"), model_name)
                checked_blocked += 1
        self.assertGreaterEqual(checked_blocked, 3)


if __name__ == "__main__":
    unittest.main()
