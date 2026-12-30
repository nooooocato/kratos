#!/usr/bin/env python3
"""Unit & red-team tests for Kratos PreInvocation odometer and child/session detection."""

from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest

from hook_fixture import make_kratos_ws, run_hook, write_jsonl


class KratosHookOdometerTests(unittest.TestCase):
    def test_root_odometer_fires_once_per_bucket_and_recovers_on_checkpoint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = make_kratos_ws(root)
            art = root / "art"
            tp = root / "transcript.jsonl"
            cid = "11111111-2222-3333-4444-555555555555"

            def invoke(inv_num: int, *, conv_id: str = cid, root_cid: str = cid) -> dict:
                rc, out = run_hook({
                    "hookEventName": "PreInvocation",
                    "cwd": str(ws),
                    "conversationId": conv_id,
                    "rootConversationId": root_cid,
                    "transcriptPath": str(tp),
                    "artifactDirectoryPath": str(art),
                    "invocationNum": inv_num,
                })
                self.assertEqual(rc, 0)
                return out

            # 1. Under 250K (even 220K) -> silent for Root
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "hi"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 50000, "cache_read_tokens": 170000},
            ])
            self.assertEqual(invoke(5), {})

            # 2. Crosses 250K mid-turn (inv=17) -> Root fires ONCE; distinct child cid uses Child profile!
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "hi"},
                {"step_index": 17, "type": "PLANNER_RESPONSE", "input_tokens": 12000, "cache_read_tokens": 245000},
            ])
            out_child = invoke(17, conv_id="child-cid-257", root_cid=cid)
            self.assertIn("injectSteps", out_child)
            self.assertIn("CHILD HARD YIELD", out_child["injectSteps"][0]["systemMessage"]["systemMessage"])

            out_250 = invoke(17)
            self.assertIn("injectSteps", out_250)
            sm = out_250["injectSteps"][0]["systemMessage"]
            self.assertIn("257K", sm["systemMessage"])
            self.assertIn("Info only", sm["systemMessage"])
            self.assertIn("do NOT pause", sm["systemMessage"])
            self.assertNotIn("CHILD", sm["systemMessage"])
            for pink_elephant in ("CRITICAL", "STOP", "/compact", "500K", "hand off", "remind the user", "cache", "cost"):
                self.assertNotIn(pink_elephant, sm["systemMessage"])
            self.assertIn("257K", sm["metadata"]["user_markdown"])

            # 3. Subsequent calls at 310K, 365K, & 0-token API error step -> debounced
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "hi"},
                {"step_index": 25, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 300000},
                {"step_index": 26, "type": "PLANNER_RESPONSE", "status": "ERROR", "input_tokens": 0, "cache_read_tokens": 0},
            ])
            self.assertEqual(invoke(26), {})
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "hi"},
                {"step_index": 30, "type": "PLANNER_RESPONSE", "input_tokens": 15000, "cache_read_tokens": 350000},
            ])
            self.assertEqual(invoke(30), {})

            # 4. Crosses 380K -> fires gentle 380K UI advisory ONCE; 420K+ stays completely silent (zero spam)
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "hi"},
                {"step_index": 40, "type": "PLANNER_RESPONSE", "input_tokens": 15000, "cache_read_tokens": 370000},
            ])
            out_380 = invoke(40)
            self.assertIn("injectSteps", out_380)
            self.assertIn("385K", out_380["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertIn("do NOT pause", out_380["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertEqual(invoke(41), {})
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "hi"},
                {"step_index": 50, "type": "PLANNER_RESPONSE", "input_tokens": 15000, "cache_read_tokens": 440000},
            ])
            self.assertEqual(invoke(50), {})

            # 5. CHECKPOINT immediately after 480K -> fires [kratos-recovery] ONCE, resets odometer, zero bloat
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "hi"},
                {"step_index": 90, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 470000},
                {"step_index": 91, "type": "CHECKPOINT", "content": "compacted"},
            ])
            out_cp = invoke(0)
            self.assertEqual(len(out_cp.get("injectSteps", [])), 1)
            rec_sm = out_cp["injectSteps"][0]["systemMessage"]
            rec_txt = rec_sm["systemMessage"]
            self.assertIn("[kratos-recovery]", rec_txt)
            self.assertIn("kratos/PROTOCOL.md", rec_txt)
            self.assertIn("kratos/tracks.md", rec_txt)
            self.assertIn("kratos/decisions/ACTIVE.md", rec_txt)
            self.assertIn("first_review_HEAD", rec_txt)
            self.assertIn("git status -sb", rec_txt)
            self.assertIn("git log -n 3 --oneline", rec_txt)
            self.assertIn("without pausing", rec_txt)
            # Clean non-/goal, non-/swarm workspace omits conditional clauses (zero bloat)
            self.assertNotIn(".work/morning-digest.md", rec_txt)
            self.assertNotIn("salvage.patch", rec_txt)
            self.assertNotIn('swarm(action="status")', rec_txt)
            # Idempotent: calling again at same CHECKPOINT offset stays completely silent
            self.assertEqual(invoke(1), {})

            # 6. Next epoch climbs back to 260K (same CHECKPOINT offset) -> odometer re-armed, NO duplicate recovery
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "hi"},
                {"step_index": 90, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 470000},
                {"step_index": 91, "type": "CHECKPOINT", "content": "compacted"},
                {"step_index": 120, "type": "PLANNER_RESPONSE", "input_tokens": 20000, "cache_read_tokens": 240000},
            ])
            out_rearmed = invoke(8)
            self.assertEqual(len(out_rearmed.get("injectSteps", [])), 1)
            self.assertIn("[kratos-odometer]", out_rearmed["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertIn("260K", out_rearmed["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_redteam_h1_child_detection_with_session_start_and_over_4kb_step0(self) -> None:
        """H1: child sessions displaced by SessionStart or >4KB step-0 route to Child profile (180K/240K/280K)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = make_kratos_ws(root)
            art = root / "art"

            # Case A: SessionStart hook at step 0 (SYSTEM_SDK, no sender=), sender= on line 2 -> 185K fires CHILD SOFT!
            tp_ss = root / "child_ss.jsonl"
            write_jsonl(tp_ss, [
                {"step_index": 0, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": "SessionStart snapshot"},
                {"step_index": 1, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "[Message] sender=parent-cid"},
                {"step_index": 5, "type": "PLANNER_RESPONSE", "input_tokens": 185000, "cache_read_tokens": 0},
            ])
            rc_a, out_a = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "child-ss",
                "transcriptPath": str(tp_ss),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_a, 0)
            self.assertIn("CHILD SOFT", out_a["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Case B: step 0 > 5 KB SYSTEM_MESSAGE -> 285K fires CHILD CRITICAL (not Root 250K!)
            tp_big = root / "child_big.jsonl"
            write_jsonl(tp_big, [
                {"step_index": 0, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "x" * 5500 + " sender=p"},
                {"step_index": 5, "type": "PLANNER_RESPONSE", "input_tokens": 285000, "cache_read_tokens": 0},
            ])
            rc_b, out_b = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "child-big",
                "transcriptPath": str(tp_big),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_b, 0)
            self.assertIn("CHILD CRITICAL", out_b["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Case C: Root session (step 0 USER_INPUT, step 1 SessionStart containing "sender=") -> 185K silent, 265K fires Root
            tp_root = root / "root_ss.jsonl"
            write_jsonl(tp_root, [
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "hello"},
                {"step_index": 1, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": "snapshot mention sender=x"},
                {"step_index": 5, "type": "PLANNER_RESPONSE", "input_tokens": 185000, "cache_read_tokens": 0},
            ])
            rc_c0, out_c0 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "root-ss",
                "transcriptPath": str(tp_root),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_c0, 0)
            self.assertEqual(out_c0, {})
            write_jsonl(tp_root, [
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "hello"},
                {"step_index": 1, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": "snapshot mention sender=x"},
                {"step_index": 6, "type": "PLANNER_RESPONSE", "input_tokens": 265000, "cache_read_tokens": 0},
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
            self.assertNotIn("CHILD", out_c["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_child_odometer_tiers_hysteresis_checkpoint_recovery_and_unwritable_fail_silent(self) -> None:
        """v1.7.2: Child 180K/240K/280K+ repeating, manual /compact cold-reload, and unwritable fail-silent."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = make_kratos_ws(root)
            art_child = root / "art_child"
            tp = root / "child.jsonl"
            root_cid = "root-0000"
            child_cid = "child-1111"

            def invoke_child(rows: list[dict], art: Path = art_child) -> dict:
                write_jsonl(tp, rows)
                rc, out = run_hook({
                    "hookEventName": "PreInvocation",
                    "cwd": str(ws),
                    "conversationId": child_cid,
                    "rootConversationId": root_cid,
                    "transcriptPath": str(tp),
                    "artifactDirectoryPath": str(art),
                })
                self.assertEqual(rc, 0)
                return out

            base = [{"step_index": 0, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": "start"}]
            # 1. Under 180K -> silent
            self.assertEqual(invoke_child(base + [{"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 175000, "cache_read_tokens": 0}]), {})
            # 2. 180K -> CHILD SOFT once, then debounced
            o180 = invoke_child(base + [{"step_index": 2, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 175000}])
            self.assertIn("CHILD SOFT", o180["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertEqual(invoke_child(base + [{"step_index": 3, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 210000}]), {})
            # 3. 240K -> CHILD HARD YIELD with kratos_ctl.py salvage & BLOCKED non-force-clean guard, then debounced
            o240 = invoke_child(base + [{"step_index": 4, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 235000}])
            s240 = o240["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("CHILD HARD YIELD", s240)
            self.assertIn("kratos_ctl.py", s240)
            self.assertIn("salvage --repo .", s240)
            self.assertIn("read-only or tree is clean", s240)
            self.assertIn("uncommitted changes (outside .work/)", s240)
            self.assertIn("do NOT discard work or force-clean", s240)
            self.assertNotIn("<plugin_dir>", s240)
            self.assertEqual(invoke_child(base + [{"step_index": 5, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 265000}]), {})
            # 4. 280K & 310K (+30K) -> CHILD CRITICAL repeating (also carries kratos_ctl salvage) + hysteresis re-arm
            o280 = invoke_child(base + [{"step_index": 6, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 275000}])
            s280 = o280["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("CHILD CRITICAL", s280)
            self.assertIn("kratos_ctl.py", s280)
            self.assertIn("read-only or tree is clean", s280)
            self.assertIn("do NOT discard work or force-clean", s280)
            self.assertEqual(invoke_child(base + [{"step_index": 7, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 295000}]), {})
            o310 = invoke_child(base + [{"step_index": 8, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 305000}])
            self.assertIn("315K", o310["injectSteps"][0]["systemMessage"]["systemMessage"])
            # Multi-step critical drop-back hysteresis: 315K -> 290K lowers bucket to 280K, so 315K re-fires!
            self.assertEqual(invoke_child(base + [{"step_index": 9, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 280000}]), {})
            o310_re = invoke_child(base + [{"step_index": 10, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 305000}])
            self.assertIn("315K", o310_re["injectSteps"][0]["systemMessage"]["systemMessage"])
            # Drop below 265K (280K - 15K) fully resets last_critical_k and re-arms 280K
            self.assertEqual(invoke_child(base + [{"step_index": 11, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 250000}]), {})
            o280_re = invoke_child(base + [{"step_index": 12, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 275000}])
            self.assertIn("CHILD CRITICAL", o280_re["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 5. Child CHECKPOINT triggers child-specific [kratos-recovery] ONCE & resets child odometer
            cp_rows = base + [{"step_index": 13, "type": "CHECKPOINT", "content": "compacted"}]
            o_cp = invoke_child(cp_rows)
            self.assertEqual(len(o_cp["injectSteps"]), 1)
            cp_txt = o_cp["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("[kratos-recovery]", cp_txt)
            self.assertIn("child session", cp_txt)
            self.assertIn("shell access", cp_txt)
            self.assertIn("zero-source playtester skips source/plan/git", cp_txt)
            self.assertIn("first_review_HEAD", cp_txt)
            self.assertIn("git log -n 1 --oneline", cp_txt)
            self.assertIn("without pausing", cp_txt)
            self.assertEqual(invoke_child(cp_rows), {})

            # 6. Second CHECKPOINT at larger byte offset re-triggers [kratos-recovery] ONCE
            cp2_rows = cp_rows + [
                {"step_index": 12, "type": "PLANNER_RESPONSE", "input_tokens": 30000, "cache_read_tokens": 0},
                {"step_index": 13, "type": "CHECKPOINT", "content": "compacted-2"},
            ]
            o_cp2 = invoke_child(cp2_rows)
            self.assertIn("[kratos-recovery]", o_cp2["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertEqual(invoke_child(cp2_rows), {})

            # 7. Unwritable artifactDirectoryPath on new CHECKPOINT MUST fail silent (zero spam!)
            blocker = root / "file_blocker"
            blocker.write_text("x", encoding="utf-8")
            self.assertEqual(
                invoke_child(cp2_rows + [{"step_index": 14, "type": "CHECKPOINT", "content": "compacted-3"}], art=blocker),
                {},
            )

            # 8. Manual /compact in Root when tokens NEVER reached 250K still triggers [kratos-recovery] ONCE
            tp_manual = root / "root_manual_compact.jsonl"
            write_jsonl(tp_manual, [
                {"step_index": 0, "type": "USER_INPUT", "content": "/compact"},
                {"step_index": 1, "type": "CHECKPOINT", "content": "manual-compact"},
                {"step_index": 2, "type": "PLANNER_RESPONSE", "input_tokens": 25000, "cache_read_tokens": 0},
            ])
            for expected_len in (1, 0):
                rc_m, out_m = run_hook({
                    "hookEventName": "PreInvocation",
                    "cwd": str(ws),
                    "conversationId": "manual-root",
                    "rootConversationId": "manual-root",
                    "transcriptPath": str(tp_manual),
                    "artifactDirectoryPath": str(root / "art_manual"),
                })
                self.assertEqual(rc_m, 0)
                self.assertEqual(len(out_m.get("injectSteps", [])), expected_len)
                if expected_len:
                    self.assertIn("[kratos-recovery]", out_m["injectSteps"][0]["systemMessage"]["systemMessage"])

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

    def test_root_gentle_no_420k_spam_same_turn_suppression_and_legacy_state_compat(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = make_kratos_ws(root)
            art = root / "art_gentle"
            tp = root / "gentle.jsonl"
            cid = "aaaa1111-2222-3333-4444-bbbb55556666"

            # Pre-seed legacy v1.7.0 state JSON without `last_critical_k` or `role`
            scratch = art / "scratch"
            scratch.mkdir(parents=True)
            digest = hashlib.sha256(cid.encode("utf-8")).hexdigest()[:16]
            (scratch / f".kratos_odometer_{digest}.json").write_text('{"fired":[250,350]}', encoding="utf-8")

            def invoke_at(tokens: int, step: int) -> dict:
                write_jsonl(tp, [
                    {"step_index": 0, "type": "USER_INPUT", "content": "goal"},
                    {"step_index": step, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": tokens - 10000},
                ])
                rc, out = run_hook({
                    "hookEventName": "PreInvocation",
                    "cwd": str(ws),
                    "conversationId": cid,
                    "rootConversationId": cid,
                    "transcriptPath": str(tp),
                    "artifactDirectoryPath": str(art),
                })
                self.assertEqual(rc, 0)
                return out

            # 1. 370K stays debounced (250K already fired in legacy state)
            self.assertEqual(invoke_at(370_000, 10), {})

            # 2. Crosses 380K -> fires gentle advisory ONCE, then 420K/450K/480K/550K stay completely silent
            out_380 = invoke_at(385_000, 20)
            self.assertIn("injectSteps", out_380)
            sm_380 = out_380["injectSteps"][0]["systemMessage"]
            self.assertIn("385K", sm_380["systemMessage"])
            self.assertIn("Info only", sm_380["systemMessage"])
            self.assertIn("do NOT pause", sm_380["systemMessage"])
            self.assertNotIn("CRITICAL", sm_380["systemMessage"])
            self.assertNotIn("STOP", sm_380["systemMessage"])
            for hi in (425_000, 455_000, 485_000, 550_000):
                self.assertEqual(invoke_at(hi, 30), {}, hi)

            # 3. CHECKPOINT emits [kratos-recovery] ONCE and resets `fired`
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "goal"},
                {"step_index": 41, "type": "CHECKPOINT", "content": "compacted"},
            ])
            rc_cp, out_cp = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": cid,
                "rootConversationId": cid,
                "transcriptPath": str(tp),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_cp, 0)
            self.assertEqual(len(out_cp.get("injectSteps", [])), 1)
            self.assertIn("[kratos-recovery]", out_cp["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 4. Jumping straight to 425K after reset fires gentle advisory once, then debounces 380K/460K/490K
            out_re = invoke_at(425_000, 50)
            self.assertIn("425K", out_re["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertNotIn("CRITICAL", out_re["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertEqual(invoke_at(380_000, 51), {})
            self.assertEqual(invoke_at(460_000, 52), {})
            self.assertEqual(invoke_at(490_000, 53), {})

            # 5. Same-turn suppression: mid-turn CHECKPOINT immediately followed by 265K emits ONLY [kratos-recovery]
            #    (never contradictory recovery + odometer in the same call), records 250 bucket, and still fires 380K later
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "goal"},
                {"step_index": 60, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 475000},
                {"step_index": 61, "type": "CHECKPOINT", "content": "auto-compacted"},
                {"step_index": 62, "type": "PLANNER_RESPONSE", "input_tokens": 15000, "cache_read_tokens": 250000},
            ])
            rc_mid, out_mid = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": cid,
                "rootConversationId": cid,
                "transcriptPath": str(tp),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_mid, 0)
            self.assertEqual(len(out_mid.get("injectSteps", [])), 1)
            self.assertIn("[kratos-recovery]", out_mid["injectSteps"][0]["systemMessage"]["systemMessage"])
            # Next turn at 275K stays silent (250 already recorded); crossing 385K fires gentle 380K once
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "goal"},
                {"step_index": 60, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 475000},
                {"step_index": 61, "type": "CHECKPOINT", "content": "auto-compacted"},
                {"step_index": 62, "type": "PLANNER_RESPONSE", "input_tokens": 15000, "cache_read_tokens": 250000},
                {"step_index": 63, "type": "PLANNER_RESPONSE", "input_tokens": 15000, "cache_read_tokens": 260000},
            ])
            rc_mid2, out_mid2 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": cid,
                "rootConversationId": cid,
                "transcriptPath": str(tp),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_mid2, 0)
            self.assertEqual(out_mid2, {})
            write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "goal"},
                {"step_index": 60, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 475000},
                {"step_index": 61, "type": "CHECKPOINT", "content": "auto-compacted"},
                {"step_index": 64, "type": "PLANNER_RESPONSE", "input_tokens": 15000, "cache_read_tokens": 370000},
            ])
            rc_mid3, out_mid3 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": cid,
                "rootConversationId": cid,
                "transcriptPath": str(tp),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_mid3, 0)
            self.assertEqual(len(out_mid3.get("injectSteps", [])), 1)
            self.assertIn("385K", out_mid3["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 6. Red-team P1: 1e400 overflow float and negative token values fail-safe without crashing or falsely clearing
            tp_bad = root / "bad_nums.jsonl"
            tp_bad.write_text(
                '{"step_index":0,"type":"USER_INPUT","content":"x"}\n'
                '{"step_index":1,"type":"PLANNER_RESPONSE","input_tokens":1e400,"cache_read_tokens":-500000}\n',
                encoding="utf-8",
            )
            rc_bn, out_bn = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "bad-num-cid",
                "rootConversationId": "bad-num-cid",
                "transcriptPath": str(tp_bad),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_bn, 0)
            self.assertEqual(out_bn, {})

    def test_redteam_v172_oversized_user_input_stale_cp_rewrite_cp_temp_isolation_and_role_switch(self) -> None:
        """P1-4, P2-1, P2-2 regressions from v1.7.2 zero-context Red-Team audit."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = make_kratos_ws(root)
            art = root / "art_r2"

            # 1. [P1-4] Root with SessionStart + >512KB USER_INPUT (with type at end of JSON) MUST stay Root (NOT Child 240K!)
            tp_big_u = root / "root_550kb_user.jsonl"
            write_jsonl(tp_big_u, [
                {"step_index": 0, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": "SessionStart"},
                {"content": "u" * 560_000, "step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT"},
                {"step_index": 2, "type": "PLANNER_RESPONSE", "input_tokens": 245000, "cache_read_tokens": 0},
            ])
            rc_bu, out_bu = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "root-550kb",
                "transcriptPath": str(tp_big_u),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_bu, 0)
            self.assertEqual(out_bu, {}, "Root at 245K must NOT trigger Child 180K/240K!")

            # 2. [P2-1] Stale historical CHECKPOINT (>1 post-CP turns ago) on brand-new state MUST NOT fire late recovery
            tp_stale = root / "stale_cp.jsonl"
            stale_rows = [
                {"step_index": 0, "type": "USER_INPUT", "content": "go"},
                {"step_index": 1, "type": "CHECKPOINT", "content": "old-compact"},
            ] + [
                {"step_index": i + 2, "type": "PLANNER_RESPONSE", "input_tokens": 40000 + i * 1000, "cache_read_tokens": 0}
                for i in range(10)
            ]
            write_jsonl(tp_stale, stale_rows)
            rc_st, out_st = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "stale-cp-cid",
                "rootConversationId": "stale-cp-cid",
                "transcriptPath": str(tp_stale),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_st, 0)
            self.assertEqual(out_st, {}, "Stale CHECKPOINT 10 turns ago on fresh state must NOT fire recovery")
            # A NEW compaction later DOES fire [kratos-recovery]
            write_jsonl(tp_stale, stale_rows + [{"step_index": 20, "type": "CHECKPOINT", "content": "fresh-compact"}])
            rc_st2, out_st2 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "stale-cp-cid",
                "rootConversationId": "stale-cp-cid",
                "transcriptPath": str(tp_stale),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_st2, 0)
            self.assertIn("[kratos-recovery]", out_st2["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 3. [P2-1] 2.6MB burst after CHECKPOINT is still caught inside 16MB tail scan (suppresses same-turn Root odometer)
            tp_burst = root / "cp_burst_2_6mb.jsonl"
            write_jsonl(tp_burst, [
                {"step_index": 0, "type": "USER_INPUT", "content": "go"},
                {"step_index": 1, "type": "CHECKPOINT", "content": "cp-burst"},
                {"step_index": 2, "type": "GENERIC", "content": "x" * (2_600_000)},
                {"step_index": 3, "type": "PLANNER_RESPONSE", "input_tokens": 260000, "cache_read_tokens": 0},
            ])
            rc_br, out_br = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "burst-cid",
                "rootConversationId": "burst-cid",
                "transcriptPath": str(tp_burst),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_br, 0)
            self.assertEqual(len(out_br.get("injectSteps", [])), 1)
            self.assertIn("[kratos-recovery]", out_br["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 4. [P2-2] Rewritten transcript landing a NEW CHECKPOINT at byte 0 re-triggers recovery & reset
            tp_rw = root / "rewrite_cp.jsonl"
            write_jsonl(tp_rw, [
                {"step_index": 1, "type": "CHECKPOINT", "content": "compact-v1"},
                {"step_index": 2, "type": "PLANNER_RESPONSE", "input_tokens": 260000, "cache_read_tokens": 0},
            ])
            rc_rw1, out_rw1 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "rw-cid",
                "rootConversationId": "rw-cid",
                "transcriptPath": str(tp_rw),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_rw1, 0)
            self.assertEqual(len(out_rw1.get("injectSteps", [])), 1)
            self.assertIn("[kratos-recovery]", out_rw1["injectSteps"][0]["systemMessage"]["systemMessage"])
            write_jsonl(tp_rw, [
                {"step_index": 9, "type": "CHECKPOINT", "content": "compact-v2"},
                {"step_index": 10, "type": "PLANNER_RESPONSE", "input_tokens": 265000, "cache_read_tokens": 0},
            ])
            rc_rw2, out_rw2 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "rw-cid",
                "rootConversationId": "rw-cid",
                "transcriptPath": str(tp_rw),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_rw2, 0)
            self.assertEqual(len(out_rw2.get("injectSteps", [])), 1)
            self.assertIn("[kratos-recovery]", out_rw2["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 5. [P2-2] Empty conversationId isolates distinct transcripts via transcriptPath hash (no %TEMP% collision)
            tp_a = root / "no_cid_a.jsonl"
            tp_b = root / "no_cid_b.jsonl"
            for tp_x in (tp_a, tp_b):
                write_jsonl(tp_x, [
                    {"step_index": 0, "type": "USER_INPUT", "content": "go"},
                    {"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 260000, "cache_read_tokens": 0},
                ])
            rc_a, out_a = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "transcriptPath": str(tp_a),
                "artifactDirectoryPath": str(art),
            })
            rc_b, out_b = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "transcriptPath": str(tp_b),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_a, 0)
            self.assertEqual(rc_b, 0)
            self.assertIn("injectSteps", out_a)
            self.assertIn("injectSteps", out_b)

            # 6. [P2-2] Role switch (Child 435K -> Root 435K via explicit rootConversationId) fires gentle Root advisory
            tp_role = root / "role_switch.jsonl"
            write_jsonl(tp_role, [
                {"step_index": 0, "type": "USER_INPUT", "content": "go"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 435000, "cache_read_tokens": 0},
            ])
            rc_r1, out_r1 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "role-cid",
                "rootConversationId": "other-root",
                "transcriptPath": str(tp_role),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_r1, 0)
            self.assertIn("CHILD CRITICAL", out_r1["injectSteps"][0]["systemMessage"]["systemMessage"])
            rc_r2, out_r2 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "role-cid",
                "rootConversationId": "role-cid",
                "transcriptPath": str(tp_role),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_r2, 0)
            self.assertIn("Info only", out_r2["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertNotIn("CHILD", out_r2["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertNotIn("CRITICAL", out_r2["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 7. [R2 P1-3] >512KB USER_INPUT at exact 512KB seam (524,293B) AND middle offset (3KB) MUST classify as Root
            for tag, user_row in (
                ("seam", {"content": "u" * 524_203, "step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT"}),
                ("mid", {"meta": "m" * 3000, "type": "USER_INPUT", "content": "u" * 530_000}),
            ):
                tp_s = root / f"root_{tag}.jsonl"
                write_jsonl(tp_s, [
                    {"step_index": 0, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": "SessionStart"},
                    user_row,
                    {"step_index": 2, "type": "PLANNER_RESPONSE", "input_tokens": 245000, "cache_read_tokens": 0},
                ])
                rc_s, out_s = run_hook({
                    "hookEventName": "PreInvocation",
                    "cwd": str(ws),
                    "conversationId": f"root-{tag}",
                    "transcriptPath": str(tp_s),
                    "artifactDirectoryPath": str(art),
                })
                self.assertEqual(rc_s, 0, tag)
                self.assertEqual(out_s, {}, f"Root {tag} at 245K must NOT route to Child profile")

            # 8. [R2 P1-4] Tracked session's FIRST auto-compaction with >=2 post-CP turns MUST recover AND re-arm 250K!
            tp_fcp = root / "first_auto_cp.jsonl"
            write_jsonl(tp_fcp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "goal"},
                {"step_index": 10, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 475000},
            ])
            rc_f0, out_f0 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "first-cp-cid",
                "rootConversationId": "first-cp-cid",
                "transcriptPath": str(tp_fcp),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_f0, 0)
            self.assertIn("Info only", out_f0["injectSteps"][0]["systemMessage"]["systemMessage"])
            write_jsonl(tp_fcp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "goal"},
                {"step_index": 10, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 475000},
                {"step_index": 11, "type": "CHECKPOINT", "content": "first-auto-compact"},
                {"step_index": 12, "type": "PLANNER_RESPONSE", "input_tokens": 160000, "cache_read_tokens": 0},
                {"step_index": 13, "type": "PLANNER_RESPONSE", "input_tokens": 165000, "cache_read_tokens": 0},
            ])
            rc_f1, out_f1 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "first-cp-cid",
                "rootConversationId": "first-cp-cid",
                "transcriptPath": str(tp_fcp),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_f1, 0)
            self.assertIn("[kratos-recovery]", out_f1["injectSteps"][0]["systemMessage"]["systemMessage"])
            write_jsonl(tp_fcp, [
                {"step_index": 0, "type": "USER_INPUT", "content": "goal"},
                {"step_index": 10, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 475000},
                {"step_index": 11, "type": "CHECKPOINT", "content": "first-auto-compact"},
                {"step_index": 12, "type": "PLANNER_RESPONSE", "input_tokens": 160000, "cache_read_tokens": 0},
                {"step_index": 13, "type": "PLANNER_RESPONSE", "input_tokens": 165000, "cache_read_tokens": 0},
                {"step_index": 14, "type": "PLANNER_RESPONSE", "input_tokens": 260000, "cache_read_tokens": 0},
            ])
            rc_f2, out_f2 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "first-cp-cid",
                "rootConversationId": "first-cp-cid",
                "transcriptPath": str(tp_fcp),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_f2, 0)
            self.assertIn("260K", out_f2["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 9. [R3 P1-5] Child with >512KB first SYSTEM_MESSAGE (rootConversationId absent) MUST still classify as Child!
            tp_big_sys = root / "child_600kb_sys.jsonl"
            write_jsonl(tp_big_sys, [
                {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "A" * 600_000},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 185000, "cache_read_tokens": 0},
            ])
            rc_bs, out_bs = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "child-600kb-sys",
                "transcriptPath": str(tp_big_sys),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_bs, 0)
            self.assertIn("CHILD SOFT", out_bs["injectSteps"][0]["systemMessage"]["systemMessage"])

if __name__ == "__main__":
    unittest.main()
