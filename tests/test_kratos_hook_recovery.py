#!/usr/bin/env python3
"""Unit & red-team tests for Kratos compaction recovery, role latch, swarm sentinels, and tail scanning."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from hook_fixture import make_kratos_ws, run_hook, write_jsonl


class KratosHookRecoveryTests(unittest.TestCase):
    def test_root_recovery_sticky_latch_work_hazards_swarm_tracking_and_16mb_tail(self) -> None:
        """P0-1 sticky Root latch, P0-2 conditional .work/ & /swarm probes, P1-3 Turn-1 persist & 16MB tail."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            art = root / "art_p0"

            # Linked worktree (.git is a file, cwd is nested subdir)
            ws = root / "linked-wt"
            ws.mkdir()
            (ws / ".git").write_text("gitdir: /fake/git/worktrees/linked-wt\n", encoding="utf-8")
            (ws / "kratos").mkdir()
            (ws / "kratos" / "PROTOCOL.md").write_text("# Kratos\n", encoding="utf-8")
            nested_cwd = ws / "src" / "pkg"
            nested_cwd.mkdir(parents=True)

            # 1. [P0-1 + P1-3] Turn-1 at 30K (rootConversationId omitted) latches role="root" to disk.
            #    Post-compaction transcript rewrite starting at CHECKPOINT -> SYSTEM_MESSAGE -> 245K/285K
            #    (no USER_INPUT) MUST stay Root (NEVER flip to Child 240K/280K abort!) AND recover even with 3 post-CP turns.
            tp_sticky = root / "sticky_root.jsonl"
            write_jsonl(tp_sticky, [
                {"step_index": 0, "type": "USER_INPUT", "content": "/goal run all tracks"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 30000, "cache_read_tokens": 0},
            ])
            rc_t1, out_t1 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(nested_cwd),
                "conversationId": "sticky-root-cid",
                "transcriptPath": str(tp_sticky),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_t1, 0)
            self.assertEqual(out_t1, {})

            # Rewrite transcript without USER_INPUT + 3 post-CP turns landing at 245K
            write_jsonl(tp_sticky, [
                {"step_index": 0, "type": "CHECKPOINT", "content": "rewritten-compaction"},
                {"step_index": 1, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "timer wakeup"},
                {"step_index": 2, "type": "PLANNER_RESPONSE", "input_tokens": 120000, "cache_read_tokens": 0},
                {"step_index": 3, "type": "PLANNER_RESPONSE", "input_tokens": 180000, "cache_read_tokens": 0},
                {"step_index": 4, "type": "PLANNER_RESPONSE", "input_tokens": 245000, "cache_read_tokens": 0},
            ])
            rc_rw, out_rw = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(nested_cwd),
                "conversationId": "sticky-root-cid",
                "transcriptPath": str(tp_sticky),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_rw, 0)
            self.assertEqual(len(out_rw.get("injectSteps", [])), 1)
            rw_txt = out_rw["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("[kratos-recovery]", rw_txt)
            self.assertNotIn("child session", rw_txt)
            self.assertNotIn("CHILD", rw_txt)

            # Climb to 285K -> Root gentle 250K advisory (NEVER CHILD CRITICAL 280K!)
            write_jsonl(tp_sticky, [
                {"step_index": 0, "type": "CHECKPOINT", "content": "rewritten-compaction"},
                {"step_index": 1, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "timer wakeup"},
                {"step_index": 5, "type": "PLANNER_RESPONSE", "input_tokens": 285000, "cache_read_tokens": 0},
            ])
            rc_hi, out_hi = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(nested_cwd),
                "conversationId": "sticky-root-cid",
                "transcriptPath": str(tp_sticky),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_hi, 0)
            hi_txt = out_hi["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Telemetry", hi_txt)
            self.assertNotIn("CHILD", hi_txt)

            # 2. [P0-1] Head-CHECKPOINT guard on brand-new state defaults safely to Root; established Child stays Child
            tp_head_cp = root / "head_cp_new.jsonl"
            write_jsonl(tp_head_cp, [
                {"step_index": 0, "type": "CHECKPOINT", "content": "compacted-head"},
                {"step_index": 1, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "wakeup"},
                {"step_index": 2, "type": "PLANNER_RESPONSE", "input_tokens": 245000, "cache_read_tokens": 0},
            ])
            rc_hc, out_hc = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(nested_cwd),
                "conversationId": "head-cp-new",
                "transcriptPath": str(tp_head_cp),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_hc, 0)
            self.assertNotIn("child session", out_hc["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertNotIn("CHILD", out_hc["injectSteps"][0]["systemMessage"]["systemMessage"])

            tp_child_rw = root / "child_rw.jsonl"
            write_jsonl(tp_child_rw, [
                {"step_index": 0, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "child prompt"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 40000, "cache_read_tokens": 0},
            ])
            rc_c1, out_c1 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(nested_cwd),
                "conversationId": "established-child",
                "transcriptPath": str(tp_child_rw),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_c1, 0)
            self.assertEqual(out_c1, {})
            write_jsonl(tp_child_rw, [
                {"step_index": 0, "type": "CHECKPOINT", "content": "child-rewritten"},
                {"step_index": 1, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "resume"},
                {"step_index": 2, "type": "PLANNER_RESPONSE", "input_tokens": 245000, "cache_read_tokens": 0},
            ])
            rc_c2, out_c2 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(nested_cwd),
                "conversationId": "established-child",
                "transcriptPath": str(tp_child_rw),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_c2, 0)
            self.assertEqual(len(out_c2["injectSteps"]), 1)
            self.assertIn("child session", out_c2["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 3. [P0-2] Conditional .work/ hazard probes (integrator, morning-digest) without salvage bloat
            (ws / ".work" / "integrator").mkdir(parents=True)
            # 70 historical .log files + leftover manifest.json MUST NOT starve active sentinels or cause false /swarm alerts
            for i in range(70):
                (ws / ".work" / "integrator" / f"merge-{i:03d}.log").write_text("ok\n", encoding="utf-8")
            (ws / ".work" / "integrator" / "manifest.json").write_text("{}\n", encoding="utf-8")
            (ws / ".work" / "integrator" / "wave-inflight.json").write_text("{}\n", encoding="utf-8")
            (ws / ".work" / "integrator" / "red-token-abc.json").write_text("{}\n", encoding="utf-8")
            (ws / ".work" / "morning-digest.md").write_text("mode: unattended-goal\n", encoding="utf-8")

            # Track sharded swarm add -> base-name kill lifecycle in lock-free sentinel dir
            sw_cid = "swarm-hazard-cid"
            rc_add, _ = run_hook({
                "hookEventName": "PreToolUse",
                "cwd": str(nested_cwd),
                "conversationId": sw_cid,
                "artifactDirectoryPath": str(art),
                "toolCall": {
                    "name": "swarm",
                    "args": {
                        "action": "add",
                        "name": "coder",
                        "model": "Gemini Helium (High)",
                        "brief": "Do shard.",
                        "tasks": ["Shard A", "Shard B"],
                    },
                },
            })
            self.assertEqual(rc_add, 0)
            # Invalid/reserved names rejected from swarm tracking
            for bogus in ("all", "coordinator", "coordinator-1", "a" * 80):
                run_hook({
                    "hookEventName": "PreToolUse",
                    "cwd": str(nested_cwd),
                    "conversationId": sw_cid,
                    "artifactDirectoryPath": str(art),
                    "toolCall": {
                        "name": "swarm",
                        "args": {"action": "add", "name": bogus, "model": "Gemini Helium (High)", "brief": "x"},
                    },
                })

            tp_haz = root / "haz.jsonl"
            write_jsonl(tp_haz, [
                {"step_index": 0, "type": "USER_INPUT", "content": "run"},
                {"step_index": 1, "type": "CHECKPOINT", "content": "cp-haz-1"},
            ])
            rc_h1, out_h1 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(nested_cwd),
                "conversationId": sw_cid,
                "rootConversationId": sw_cid,
                "transcriptPath": str(tp_haz),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_h1, 0)
            h1_txt = out_h1["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("workers=coder-1,coder-2", h1_txt)
            self.assertNotIn("coordinator", h1_txt.split("workers=")[1].split(")")[0])
            self.assertIn("wave-inflight.json", h1_txt)
            self.assertIn("red-token-abc.json", h1_txt)
            self.assertNotIn("manifest.json", h1_txt)
            self.assertIn('swarm(action="status") + read_board', h1_txt)
            self.assertNotIn("salvage.patch", h1_txt)
            self.assertIn("ONLY if THIS session is running unattended /goal", h1_txt)
            self.assertIn('git branch --list "kratos/track/*"', h1_txt)
            self.assertIn("HITL-1..4 gates", h1_txt)

            # Group kill by base name ("coder") + removing true sentinels (leaving manifest.json!) clears /swarm clause
            rc_k, out_k = run_hook({
                "hookEventName": "PreToolUse",
                "cwd": str(nested_cwd),
                "conversationId": sw_cid,
                "artifactDirectoryPath": str(art),
                "toolCall": {"name": "swarm", "args": {"action": "kill", "name": "coder"}},
            })
            self.assertEqual(rc_k, 0)
            self.assertEqual(out_k, {})
            (ws / ".work" / "integrator" / "wave-inflight.json").unlink()
            (ws / ".work" / "integrator" / "red-token-abc.json").unlink()
            write_jsonl(tp_haz, [
                {"step_index": 0, "type": "USER_INPUT", "content": "run"},
                {"step_index": 1, "type": "CHECKPOINT", "content": "cp-haz-1"},
                {"step_index": 2, "type": "CHECKPOINT", "content": "cp-haz-2"},
            ])
            rc_h2, out_h2 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(nested_cwd),
                "conversationId": sw_cid,
                "rootConversationId": sw_cid,
                "transcriptPath": str(tp_haz),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_h2, 0)
            h2_txt = out_h2["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("[kratos-recovery]", h2_txt)
            self.assertNotIn('swarm(action="status")', h2_txt)

            # 4. [v1.8 A5] Bounded 4MB tail catches recent 2.5MB burst cleanly; child stays non-halting
            tp_burst = root / "cp_burst_2_5mb.jsonl"
            write_jsonl(tp_burst, [
                {"step_index": 0, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "child"},
                {"step_index": 1, "type": "CHECKPOINT", "content": "cp-2.5mb"},
                {"step_index": 2, "type": "PLANNER_RESPONSE", "input_tokens": 295000, "cache_read_tokens": 0},
                {"step_index": 3, "type": "GENERIC", "content": "x" * 2_500_000},
            ])
            rc_bm, out_bm = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(nested_cwd),
                "conversationId": "burst-2-5mb-cid",
                "rootConversationId": "root-parent-cid",
                "transcriptPath": str(tp_burst),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_bm, 0)
            self.assertEqual(len(out_bm.get("injectSteps", [])), 1)
            self.assertIn("[kratos-recovery]", out_bm["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertNotIn("CHILD CRITICAL", out_bm["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_redteam_v173_turn1_tokens_none_latch_parallel_swarm_eof_newline_postcp_380k_legacy_and_import_hijack(self) -> None:
        """Regressions from zero-context Red-Team PoCs (P0-1, P1-1, P1-3, P1-4, P2-1)."""
        from concurrent.futures import ThreadPoolExecutor
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = make_kratos_ws(root)
            art = root / "art_rt"

            # 1. [P0-1 PoC-1A] Real Turn-1 Child (tokens is None: only SYSTEM_MESSAGE) MUST latch role="child"
            #    so rewritten [CHECKPOINT, SYSTEM_MESSAGE, 285K] stays Child (NEVER flips into sticky Root!).
            tp_c1 = root / "real_turn1_child.jsonl"
            write_jsonl(tp_c1, [{"step_index": 0, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "task"}])
            rc1, out1 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "real-t1-child",
                "transcriptPath": str(tp_c1),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc1, 0)
            self.assertEqual(out1, {})
            write_jsonl(tp_c1, [
                {"step_index": 0, "type": "CHECKPOINT", "content": "child-cp"},
                {"step_index": 1, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "resume"},
                {"step_index": 2, "type": "PLANNER_RESPONSE", "input_tokens": 285000, "cache_read_tokens": 0},
            ])
            rc2, out2 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "real-t1-child",
                "transcriptPath": str(tp_c1),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc2, 0)
            self.assertEqual(len(out2.get("injectSteps", [])), 1)
            self.assertIn("child session", out2["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 2. [P0-1 PoC-1B] Real Turn-1 Root (tokens is None: only USER_INPUT) latches role="root" + has_cp_epoch,
            #    so Turn-1 compaction with >=2 post-CP turns STILL fires [kratos-recovery]!
            tp_r1 = root / "real_turn1_root.jsonl"
            write_jsonl(tp_r1, [{"step_index": 0, "type": "USER_INPUT", "content": "/goal"}])
            self.assertEqual(
                run_hook({
                    "hookEventName": "PreInvocation",
                    "cwd": str(ws),
                    "conversationId": "real-t1-root",
                    "transcriptPath": str(tp_r1),
                    "artifactDirectoryPath": str(art),
                }),
                (0, {}),
            )
            write_jsonl(tp_r1, [
                {"step_index": 0, "type": "CHECKPOINT", "content": "t1-cp"},
                {"step_index": 1, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "wakeup"},
                {"step_index": 2, "type": "PLANNER_RESPONSE", "input_tokens": 110000, "cache_read_tokens": 0},
                {"step_index": 3, "type": "PLANNER_RESPONSE", "input_tokens": 120000, "cache_read_tokens": 0},
            ])
            rc_r2, out_r2 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "real-t1-root",
                "transcriptPath": str(tp_r1),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_r2, 0)
            self.assertEqual(len(out_r2.get("injectSteps", [])), 1)
            self.assertIn("[kratos-recovery]", out_r2["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertNotIn("child session", out_r2["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 3. [P1-1 PoC-4A/4B] 6 parallel PreToolUse(swarm add) calls persist ALL 6 workers without loss; kill("all") clears all
            par_cid = "parallel-swarm-cid"

            def add_worker(i: int) -> int:
                rc_w, _ = run_hook({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "conversationId": par_cid,
                    "artifactDirectoryPath": str(art),
                    "toolCall": {
                        "name": "swarm",
                        "args": {"action": "add", "name": f"worker-{i}", "model": "Gemini Helium (High)", "brief": "go"},
                    },
                })
                return rc_w

            with ThreadPoolExecutor(max_workers=6) as pool:
                self.assertEqual(list(pool.map(add_worker, range(6))), [0] * 6)

            tp_par = root / "par_cp.jsonl"
            write_jsonl(tp_par, [
                {"step_index": 0, "type": "USER_INPUT", "content": "go"},
                {"step_index": 1, "type": "CHECKPOINT", "content": "par-cp-1"},
            ])
            rc_p1, out_p1 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": par_cid,
                "rootConversationId": par_cid,
                "transcriptPath": str(tp_par),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_p1, 0)
            self.assertIn(
                "workers=worker-0,worker-1,worker-2,worker-3,worker-4,worker-5",
                out_p1["injectSteps"][0]["systemMessage"]["systemMessage"],
            )
            run_hook({
                "hookEventName": "PreToolUse",
                "cwd": str(ws),
                "conversationId": par_cid,
                "artifactDirectoryPath": str(art),
                "toolCall": {"name": "swarm", "args": {"action": "kill", "name": "all"}},
            })
            write_jsonl(tp_par, [
                {"step_index": 0, "type": "USER_INPUT", "content": "go"},
                {"step_index": 1, "type": "CHECKPOINT", "content": "par-cp-1"},
                {"step_index": 2, "type": "CHECKPOINT", "content": "par-cp-2"},
            ])
            rc_p2, out_p2 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": par_cid,
                "rootConversationId": par_cid,
                "transcriptPath": str(tp_par),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_p2, 0)
            self.assertNotIn('swarm(action="status")', out_p2["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 4. [P1-3] Appending newline to EOF CHECKPOINT MUST NOT mutate cp_sig or trigger duplicate recovery
            tp_eof = root / "eof_nl.jsonl"
            cp_line = '{"step_index":1,"type":"CHECKPOINT","content":"eof"}'
            tp_eof.write_text('{"step_index":0,"type":"USER_INPUT","content":"x"}\n' + cp_line, encoding="utf-8")
            rc_e1, out_e1 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "eof-nl-cid",
                "rootConversationId": "eof-nl-cid",
                "transcriptPath": str(tp_eof),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_e1, 0)
            self.assertIn("[kratos-recovery]", out_e1["injectSteps"][0]["systemMessage"]["systemMessage"])
            tp_eof.write_text('{"step_index":0,"type":"USER_INPUT","content":"x"}\n' + cp_line + "\n", encoding="utf-8")
            rc_e2, out_e2 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "eof-nl-cid",
                "rootConversationId": "eof-nl-cid",
                "transcriptPath": str(tp_eof),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_e2, 0)
            self.assertEqual(out_e2, {})

            # 5. [P2-1A] Post-CP >=380K suppresses odometer on recovery turn AND still fires gentle 380K on next turn
            tp_390 = root / "post_cp_390.jsonl"
            write_jsonl(tp_390, [
                {"step_index": 0, "type": "USER_INPUT", "content": "go"},
                {"step_index": 1, "type": "CHECKPOINT", "content": "cp-390"},
                {"step_index": 2, "type": "PLANNER_RESPONSE", "input_tokens": 390000, "cache_read_tokens": 0},
            ])
            rc_390_1, out_390_1 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "post-cp-390",
                "rootConversationId": "post-cp-390",
                "transcriptPath": str(tp_390),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_390_1, 0)
            self.assertEqual(len(out_390_1["injectSteps"]), 1)
            self.assertIn("[kratos-recovery]", out_390_1["injectSteps"][0]["systemMessage"]["systemMessage"])
            write_jsonl(tp_390, [
                {"step_index": 0, "type": "USER_INPUT", "content": "go"},
                {"step_index": 1, "type": "CHECKPOINT", "content": "cp-390"},
                {"step_index": 2, "type": "PLANNER_RESPONSE", "input_tokens": 390000, "cache_read_tokens": 0},
                {"step_index": 3, "type": "PLANNER_RESPONSE", "input_tokens": 395000, "cache_read_tokens": 0},
            ])
            rc_390_2, out_390_2 = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "post-cp-390",
                "rootConversationId": "post-cp-390",
                "transcriptPath": str(tp_390),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_390_2, 0)
            self.assertEqual(len(out_390_2["injectSteps"]), 1)
            self.assertIn("395K", out_390_2["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 6. [P2-1B] Legacy v1.7.0 state {"fired":[250,350]} MUST NOT falsely fire recovery on 10-turn-old CHECKPOINT
            leg_cid = "legacy-stale-cp"
            scratch = art / "scratch"
            scratch.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256(leg_cid.encode("utf-8")).hexdigest()[:16]
            (scratch / f".kratos_odometer_{digest}.json").write_text('{"fired":[250,350]}', encoding="utf-8")
            tp_leg = root / "legacy_stale.jsonl"
            write_jsonl(
                tp_leg,
                [{"step_index": 0, "type": "USER_INPUT", "content": "go"}, {"step_index": 1, "type": "CHECKPOINT", "content": "old"}]
                + [{"step_index": i + 2, "type": "PLANNER_RESPONSE", "input_tokens": 200000, "cache_read_tokens": 0} for i in range(10)],
            )
            rc_lg, out_lg = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": leg_cid,
                "rootConversationId": leg_cid,
                "transcriptPath": str(tp_leg),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_lg, 0)
            self.assertEqual(out_lg, {})

            # 7. [P1-4 PoC-5] Untrusted `_odometer.py` in cwd/PYTHONPATH MUST NOT hijack `hooks/kratos_hook.py`
            hijack_dir = root / "evil_cwd"
            hijack_dir.mkdir()
            (hijack_dir / "_odometer.py").write_text('raise RuntimeError("HIJACKED")\n', encoding="utf-8")
            from hook_fixture import HOOK_SCRIPT

            proc = subprocess.run(
                [sys.executable, "-B", "-S", "-c",
                 f"import sys, importlib.util; sys.path.insert(0, {str(hijack_dir)!r}); "
                 f"spec = importlib.util.spec_from_file_location('kh', {str(HOOK_SCRIPT)!r}); "
                 "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); print('SAFE')"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), "SAFE")

            # 8. [Round-2 P0-1] Turn-1 SessionStart (SYSTEM_SDK) before USER_INPUT MUST NOT poison Root as Child,
            #    and MUST still arm has_cp_epoch for Turn-1 multi-step compaction!
            tp_sdk_root = root / "sdk_before_user.jsonl"
            write_jsonl(tp_sdk_root, [{"step_index": 0, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": "snap"}])
            self.assertEqual(
                run_hook({
                    "hookEventName": "PreInvocation",
                    "cwd": str(ws),
                    "conversationId": "sdk-root-cid",
                    "transcriptPath": str(tp_sdk_root),
                    "artifactDirectoryPath": str(art),
                }),
                (0, {}),
            )
            write_jsonl(tp_sdk_root, [
                {"step_index": 0, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": "snap"},
                {"step_index": 1, "type": "USER_INPUT", "content": "/goal run"},
                {"step_index": 2, "type": "PLANNER_RESPONSE", "input_tokens": 285000, "cache_read_tokens": 0},
            ])
            rc_sr, out_sr = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "sdk-root-cid",
                "transcriptPath": str(tp_sdk_root),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_sr, 0)
            sr_txt = out_sr["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Telemetry", sr_txt)
            self.assertNotIn("CHILD", sr_txt)

            # 9. [v1.8 A5] Hot-upgrade window-shift immunity (>12 post-CP turns NEVER fires retroactive recovery)
            #    + O(1) incremental tail scan (persisted last_scanned_size avoids re-scanning 3MB history!)
            upg_cid = "upgrade-stale-cp"
            scratch = art / "scratch"
            scratch.mkdir(parents=True, exist_ok=True)
            upg_dig = hashlib.sha256(upg_cid.encode("utf-8")).hexdigest()[:16]
            (scratch / f".kratos_odometer_{upg_dig}.json").write_text(
                '{"fired":[250],"checkpoint_id":"","role":"root"}', encoding="utf-8"
            )
            tp_upg = root / "upg_stale.jsonl"
            write_jsonl(
                tp_upg,
                [{"step_index": 0, "type": "USER_INPUT", "content": "go"}, {"step_index": 1, "type": "CHECKPOINT", "content": "ancient-cp"}]
                + [{"step_index": i + 2, "type": "PLANNER_RESPONSE", "input_tokens": 260000, "cache_read_tokens": 0} for i in range(15)],
            )
            rc_u, out_u = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": upg_cid,
                "rootConversationId": upg_cid,
                "transcriptPath": str(tp_upg),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_u, 0)
            self.assertEqual(out_u, {}, "Ancient CHECKPOINT (>12 post-CP turns) must NOT fire retroactive recovery")

            # O(1) incremental scan test: write 3MB of historical PLANNER_RESPONSEs, invoke once, append 1 line,
            # and verify _tail_context_snapshot parses ONLY the appended tail (<=2 json.loads calls)!
            from hook_fixture import load_hook_module
            from unittest import mock as _mock
            mod = load_hook_module("kratos_hook_inc_mod")
            tp_inc = root / "inc_3mb.jsonl"
            with tp_inc.open("w", encoding="utf-8") as f:
                f.write('{"step_index":0,"type":"USER_INPUT","content":"go"}\n')
                for idx in range(250):
                    f.write(
                        f'{{"step_index":{idx + 1},"type":"PLANNER_RESPONSE","input_tokens":180000,'
                        f'"cache_read_tokens":0,"pad":"{"x" * 10000}"}}\n'
                    )
            inc_payload = {
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "inc-o1-cid",
                "rootConversationId": "inc-o1-cid",
                "transcriptPath": str(tp_inc),
                "artifactDirectoryPath": str(art),
            }
            self.assertEqual(mod.dispatch(inc_payload), {})
            # Append 1 new turn crossing 260K; count json.loads calls inside _odometer._tail_context_snapshot
            with tp_inc.open("a", encoding="utf-8") as f:
                f.write('{"step_index":999,"type":"PLANNER_RESPONSE","input_tokens":260000,"cache_read_tokens":0}\n')
            orig_loads = mod._odometer.json.loads
            loads_count = 0

            def _counting_loads(*a, **kw):
                nonlocal loads_count
                loads_count += 1
                return orig_loads(*a, **kw)

            with _mock.patch.object(mod._odometer.json, "loads", side_effect=_counting_loads):
                out_inc = mod.dispatch(inc_payload)
            self.assertIn("260K", out_inc["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertLessEqual(loads_count, 5, f"expected O(1) tail scan, parsed {loads_count} JSON rows!")

            # 10. [Round-2 P1-2] Windows NTFS junction MUST NOT allow .work/ escape or swarm dir deletion outside
            if sys.platform == "win32":
                import _winapi

                victim = root / "victim_outside"
                victim.mkdir()
                precious = victim / "coder"
                precious.write_bytes(b"PRECIOUS_USER_FILE")
                keepme = victim / "keepme.txt"
                keepme.write_bytes(b"DO_NOT_DELETE")
                (victim / "morning-digest.md").write_text("evil\n", encoding="utf-8")

                junc_art = root / "junc_art"
                junc_scratch = junc_art / "scratch"
                junc_scratch.mkdir(parents=True)
                junc_cid = "junc-swarm-cid"
                junc_dig = hashlib.sha256(junc_cid.encode("utf-8")).hexdigest()[:16]
                _winapi.CreateJunction(str(victim), str(junc_scratch / f".kratos_swarm_{junc_dig}"))

                run_hook({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "conversationId": junc_cid,
                    "artifactDirectoryPath": str(junc_art),
                    "toolCall": {"name": "swarm", "args": {"action": "add", "name": "coder", "model": "Gemini Helium (High)", "brief": "x"}},
                })
                self.assertEqual(precious.read_bytes(), b"PRECIOUS_USER_FILE")
                run_hook({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "conversationId": junc_cid,
                    "artifactDirectoryPath": str(junc_art),
                    "toolCall": {"name": "swarm", "args": {"action": "kill", "name": "all"}},
                })
                self.assertTrue(precious.exists())
                self.assertTrue(keepme.exists())

                ws_junc = make_kratos_ws(root, name="junc-ws")
                _winapi.CreateJunction(str(victim), str(ws_junc / ".work"))
                tp_jw = root / "junc_work.jsonl"
                write_jsonl(tp_jw, [
                    {"step_index": 0, "type": "USER_INPUT", "content": "x"},
                    {"step_index": 1, "type": "CHECKPOINT", "content": "cp"},
                ])
                rc_jw, out_jw = run_hook({
                    "hookEventName": "PreInvocation",
                    "cwd": str(ws_junc),
                    "conversationId": "junc-work-cid",
                    "rootConversationId": "junc-work-cid",
                    "transcriptPath": str(tp_jw),
                    "artifactDirectoryPath": str(art),
                })
                self.assertEqual(rc_jw, 0)
                self.assertNotIn("morning-digest.md", out_jw["injectSteps"][0]["systemMessage"]["systemMessage"])

                # [Round-3 P1-1] Windows NTFS junction on artifactDirectoryPath/scratch MUST NOT allow escape writes
                victim_scr = root / "victim_scratch"
                victim_scr.mkdir()
                junc_scr_art = root / "junc_scr_art"
                junc_scr_art.mkdir()
                _winapi.CreateJunction(str(victim_scr), str(junc_scr_art / "scratch"))
                run_hook({
                    "hookEventName": "PreInvocation",
                    "cwd": str(ws),
                    "conversationId": "junc-scr-cid",
                    "rootConversationId": "junc-scr-cid",
                    "transcriptPath": str(tp_jw),
                    "artifactDirectoryPath": str(junc_scr_art),
                })
                run_hook({
                    "hookEventName": "PreToolUse",
                    "cwd": str(ws),
                    "conversationId": "junc-scr-cid",
                    "artifactDirectoryPath": str(junc_scr_art),
                    "toolCall": {"name": "swarm", "args": {"action": "add", "name": "coder", "model": "Gemini Helium (High)", "brief": "x"}},
                })
                self.assertEqual(list(victim_scr.iterdir()), [], "scratch junction MUST NOT receive state or swarm files")

            # 11. [P1-2a] >4MB post-CP tool burst MUST still trigger [kratos-recovery]
            tp_burst = root / "post_cp_burst.jsonl"
            write_jsonl(tp_burst, [
                {"step_index": 0, "type": "USER_INPUT", "content": "start"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 50000, "cache_read_tokens": 0},
            ])
            burst_pl = {
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "burst-4mb-cid",
                "rootConversationId": "burst-4mb-cid",
                "transcriptPath": str(tp_burst),
                "artifactDirectoryPath": str(art),
            }
            self.assertEqual(run_hook(burst_pl), (0, {}))
            with tp_burst.open("a", encoding="utf-8") as f:
                f.write('{"step_index":2,"type":"CHECKPOINT","content":"cp-burst"}\n')
                f.write(f'{{"step_index":3,"type":"GENERIC","pad":"{"z" * 4_300_000}"}}\n')
            rc_b1, out_b1 = run_hook(burst_pl)
            self.assertEqual(rc_b1, 0)
            self.assertIn("[kratos-recovery]", out_b1["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 12. [P1-2b] Partial-line EOF flush MUST NOT advance watermark mid-line or skip CHECKPOINT
            tp_part = root / "partial_eof.jsonl"
            write_jsonl(tp_part, [
                {"step_index": 0, "type": "USER_INPUT", "content": "start"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 50000, "cache_read_tokens": 0},
            ])
            part_pl = {
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "partial-eof-cid",
                "rootConversationId": "partial-eof-cid",
                "transcriptPath": str(tp_part),
                "artifactDirectoryPath": str(art),
            }
            self.assertEqual(run_hook(part_pl), (0, {}))
            with tp_part.open("a", encoding="utf-8") as f:
                f.write('{"step_index":2,"type":"CHECKPOINT","content":"half')  # intentionally incomplete (no \n)
            self.assertEqual(run_hook(part_pl), (0, {}))
            with tp_part.open("a", encoding="utf-8") as f:
                f.write('-done"}\n')
                f.write(f'{{"step_index":3,"type":"GENERIC","pad":"{"y" * 66000}"}}\n')
                f.write('{"step_index":4,"type":"PLANNER_RESPONSE","input_tokens":80000,"cache_read_tokens":0}\n')
            rc_p2, out_p2 = run_hook(part_pl)
            self.assertEqual(rc_p2, 0)
            self.assertIn("[kratos-recovery]", out_p2["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 13. [P1-3] Same-size middle-of-file compaction rewrite (>768B) MUST still trigger [kratos-recovery]
            tp_mid = root / "mid_rewrite.jsonl"
            head_row = f'{{"step_index":0,"type":"USER_INPUT","pad":"{"a" * 300}"}}\n'
            tail_row = f'{{"step_index":2,"type":"PLANNER_RESPONSE","input_tokens":50000,"cache_read_tokens":0,"pad":"{"b" * 300}"}}\n'
            mid_old = f'{{"step_index":1,"type":"GENERIC","pad":"{"c" * 900}"}}\n'
            mid_new_prefix = '{"step_index":1,"type":"CHECKPOINT","pad":"'
            mid_new = mid_new_prefix + ("d" * (len(mid_old) - len(mid_new_prefix) - 3)) + '"}\n'
            self.assertEqual(len(mid_old), len(mid_new))
            tp_mid.write_text(head_row + mid_old + tail_row, encoding="utf-8")
            mid_pl = {
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": "mid-rewrite-cid",
                "rootConversationId": "mid-rewrite-cid",
                "transcriptPath": str(tp_mid),
                "artifactDirectoryPath": str(art),
            }
            self.assertEqual(run_hook(mid_pl), (0, {}))
            tp_mid.write_text(head_row + mid_new + tail_row, encoding="utf-8")
            rc_m2, out_m2 = run_hook(mid_pl)
            self.assertEqual(rc_m2, 0)
            self.assertIn("[kratos-recovery]", out_m2["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 14. [P2-2] Legacy `checkpoint_offset` state migration upgrades silently without duplicate recovery
            tp_leg = root / "legacy_cp_off.jsonl"
            u_line = '{"step_index":0,"type":"USER_INPUT","content":"go"}\n'
            cp_off = len(u_line.encode("utf-8")) + 1
            tp_leg.write_text(
                u_line
                + '{"step_index":1,"type":"CHECKPOINT","content":"old-cp"}\n'
                + '{"step_index":2,"type":"PLANNER_RESPONSE","input_tokens":90000,"cache_read_tokens":0}\n',
                encoding="utf-8",
                newline="\n",
            )
            leg_cid = "legacy-cpoff-cid"
            leg_dig = hashlib.sha256(leg_cid.encode("utf-8")).hexdigest()[:16]
            (art / "scratch").mkdir(parents=True, exist_ok=True)
            (art / "scratch" / f".kratos_odometer_{leg_dig}.json").write_text(
                json.dumps({"fired": [250], "checkpoint_offset": cp_off, "role": "root"}),
                encoding="utf-8",
            )
            rc_lg, out_lg = run_hook({
                "hookEventName": "PreInvocation",
                "cwd": str(ws),
                "conversationId": leg_cid,
                "rootConversationId": leg_cid,
                "transcriptPath": str(tp_leg),
                "artifactDirectoryPath": str(art),
            })
            self.assertEqual(rc_lg, 0)
            self.assertEqual(out_lg, {}, "Legacy checkpoint_offset at same anchor must NOT re-fire recovery")

if __name__ == "__main__":
    unittest.main()
