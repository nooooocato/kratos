#!/usr/bin/env python3
"""Unit & red-team tests for Kratos PreToolUse guards, hooks.json, and agy-models SSOT."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re as _re
import tempfile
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
            # Real `-B -S` subprocess smoke test: missing mentions_only -> overwritten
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

            # Pure-logic matrix via mod.dispatch() (M2: mentions_only=false, monitor-service, sharded tasks)
            for args in (
                {"action": "add", "name": "coder-2", "brief": "Use swarm_wait(mentions_only=false)."},
                {"action": "add", "name": "monitor-service", "brief": "Fix monitor service bug."},
                {"action": "add", "name": "coder", "tasks": ["Shard A", "Shard B"]},
            ):
                out_m = mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "toolCall": {"name": "swarm", "args": args},
                })
                self.assertEqual(out_m.get("decision"), "allow", args)
                self.assertIn("mentions_only=true", out_m["overwrite"]["brief"], args)

            # Compliant mentions_only=true (with fast-cli hint disabled) / non-add / true monitor|narrator(-N) -> {}
            with mock.patch.dict(os.environ, {"KRATOS_DISABLE_FAST_HINT": "1"}, clear=False):
                for extra in (
                    {"action": "add", "name": "coder-3", "brief": "Wait with swarm_wait(mentions_only=true)."},
                    {"action": "add", "name": "coder-4", "brief": "Pass mentions_only: true."},
                    {"action": "status"},
                    {"action": "kill", "name": "coder-1"},
                    {"action": "add", "name": "monitor", "brief": "Run timer loop."},
                    {"action": "add", "name": "monitor-1", "brief": "Run timer loop."},
                    {"action": "add", "name": "narrator-2", "brief": "Update overview."},
                ):
                    out3 = mod.dispatch({
                        "hookEventName": "PreToolUse",
                        "cwd": str(ws),
                        "toolCall": {"name": "swarm", "args": extra},
                    })
                    self.assertEqual(out3, {}, extra)

    def test_swarm_add_fast_cli_detection_dedup_exempt_and_350k_goal_guard(self) -> None:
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
        mod = load_hook_module("kratos_hook_subagent_mod")
        with tempfile.TemporaryDirectory() as td:
            ws = make_kratos_ws(Path(td))
            # Real `-B -S` subprocess smoke for deny + allow
            rc_deny, out_deny = run_hook({
                "hookEventName": "PreToolUse",
                "cwd": str(ws),
                "modelName": "gemini-4-neon-xhigh",
                "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "self", "Role": "W", "Prompt": "go", "Model": "inherit"}},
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

            # Full 48-combo flagship matrix via mod.dispatch() (zero process-spawn overhead)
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
                    out = mod.dispatch({
                        "hookEventName": "PreToolUse",
                        "cwd": str(ws),
                        "modelName": caller,
                        "toolCall": {"name": "invoke_subagent", "args": args},
                    })
                    self.assertEqual(out.get("decision"), "deny", (caller, model_arg))
                    self.assertIn("agy-models.md", out.get("reason", ""))

            # Non-flagship callers or image-generator -> allowed
            for caller, tname in (
                ("gemini-4-neon-high", "research"),
                ("gemini-helium-xhigh", "self"),
                ("gemini-4-carbon-medium", "self"),
                ("gemini-4-neon-xhigh", "image-generator"),
            ):
                out = mod.dispatch({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "modelName": caller,
                    "toolCall": {
                        "name": "invoke_subagent",
                        "args": {"TypeName": tname, "Model": "inherit"},
                    },
                })
                self.assertEqual(out, {}, (caller, tname))

    def test_agy_models_ssot_matches_flagship_regex(self) -> None:
        mod = load_hook_module("kratos_hook_ssot_mod")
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
