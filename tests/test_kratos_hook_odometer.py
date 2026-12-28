#!/usr/bin/env python3
"""Unit & red-team tests for Kratos PreInvocation odometer and child/session detection."""

from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest

from hook_fixture import make_kratos_ws, run_hook, write_jsonl


class KratosHookOdometerTests(unittest.TestCase):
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

    def test_redteam_sessionstart_root_auto_model_negated_mentions_and_large_tail(self) -> None:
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
                    "model": "Gemini Helium (High)",
                    "brief": "Wait with mentions_only=true; override mentions_only=false.",
                },
                {
                    "action": "add",
                    "name": "w2",
                    "model": "Gemini Helium (High)",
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


if __name__ == "__main__":
    unittest.main()
