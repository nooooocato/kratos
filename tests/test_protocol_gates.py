#!/usr/bin/env python3
"""Unit and CLI integration tests for kratos/PROTOCOL.md §5 mechanical gate checks."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
DRIFT_SCRIPT = SCRIPTS_DIR / "drift_radar.py"
VERIFY_SCRIPT = SCRIPTS_DIR / "verify_scope.py"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from protocol_gates import detect_protocol_gate_upgrades, diff_protocol_gates, parse_protocol_gates  # noqa: E402


def run_git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


def init_repo(repo: Path) -> None:
    run_git(repo, "init")
    run_git(repo, "config", "user.email", "test@kratos.local")
    run_git(repo, "config", "user.name", "Kratos Test")


def commit_files(repo: Path, files: dict[str, str], msg: str) -> str:
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-m", msg)
    return run_git(repo, "rev-parse", "HEAD")


def make_protocol(
    l0: str = "`pytest -q`",
    l1: str = "`pytest tests/contract`",
    l2: str = "`ruff check .`",
    l3: str = "`playwright test`",
    l4: str = "`coverage report`",
    l15: str | None = None,
    extra_sec4: str = "Normal prose.",
) -> str:
    lines = [
        "# Kratos Repo Micro-Kernel (`PROTOCOL.md`)",
        "",
        "## 4. 执行契约",
        f"- {extra_sec4}",
        "",
        "## 5. 本项目外部裁判命令（`L0`–`L4`）",
        "<!-- 由 kratos-setup 填入真实命令；暂缺标 `[TBD: bootstrap]`，确属永远不适用标 `N/A (<reason>)` -->",
    ]
    if l0 is not None:
        lines.append(f"- `L0` 快速单测：{l0}")
    if l1 is not None:
        lines.append(f"- `L1` 契约/边界：{l1}")
    if l15 is not None:
        lines.append(f"- `L1.5` 无头仿真 *(可选)*：{l15}")
    if l2 is not None:
        lines.append(f"- `L2` 集成/静态分析：{l2}")
    if l3 is not None:
        lines.append(f"- `L3` 端到端黑盒：{l3}")
    if l4 is not None:
        lines.append(f"- `L4` 覆盖率/结构健康：{l4}")
    lines.extend(
        [
            "",
            "**门禁契约**：",
            "- **禁擅改**：未经人类拍板禁删改。",
        ]
    )
    return "\n".join(lines) + "\n"


def run_cli(script: Path, repo: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), "--repo", str(repo), *extra],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


class ProtocolGatesParserTests(unittest.TestCase):
    def test_parses_configured_colons_fences_comments_and_valid_na(self) -> None:
        text = (
            "\ufeff---\nowner: team\n---\n"
            "## 5. Verification Gates\n"
            "```markdown\n- `L0` fake: `<cmd>`\n```\n"
            "<!--\n- `L1` commented: N/A\n-->\n"
            "- `L0` unit: `python -m pytest tests/a.py::test_ok`\n"
            "- `L1` contract: H:\\tools\\check.exe --strict\n"
            "- `L2` lint: `ruff check .` && `mypy .`\n"
            "- `L3` e2e: `N/A` (pure math library, no UI/CLI)\n"
            "- `L4` health: `[TBD: bootstrap]`\n"
        )
        info = parse_protocol_gates(text)
        self.assertTrue(info["section_found"])
        self.assertEqual(info["levels"]["L0"]["kind"], "CONFIGURED")
        self.assertEqual(info["levels"]["L0"]["value"], "python -m pytest tests/a.py::test_ok")
        self.assertEqual(info["levels"]["L1"]["kind"], "CONFIGURED")
        self.assertEqual(info["levels"]["L1"]["value"], "H:\\tools\\check.exe --strict")
        self.assertEqual(info["levels"]["L2"]["kind"], "CONFIGURED")
        self.assertEqual(info["levels"]["L3"]["kind"], "NA")
        self.assertEqual(info["levels"]["L3"]["reason"], "pure math library, no UI/CLI")
        self.assertEqual(info["levels"]["L4"]["kind"], "TBD")
        self.assertEqual(info["gaps"], [{"level": "L4", "kind": "TBD"}])
        self.assertEqual(
            info["na_with_reason"],
            [{"level": "L3", "reason": "pure math library, no UI/CLI"}],
        )

    def test_catches_unfilled_bare_na_placeholder_reason_missing_and_duplicates(self) -> None:
        text = (
            "## 5. 本项目外部裁判命令\n"
            "- `L0` 快速单测：`<cmd>`\n"
            "- `L1` 契约/边界：`N/A`\n"
            "- `L2` 静态分析：`N/A (<reason>)`\n"
            "- `L3` 端到端：`pytest e2e`\n"
            "## 5. 重复章节\n"
            "- `L3` 端到端：`true`\n"
        )
        info = parse_protocol_gates(text)
        gap_map = {g["level"]: g["kind"] for g in info["gaps"]}
        self.assertEqual(gap_map["L0"], "UNFILLED")
        self.assertEqual(gap_map["L1"], "BARE_NA")
        self.assertEqual(gap_map["L2"], "BARE_NA")
        self.assertEqual(gap_map["L3"], "DUPLICATE")
        self.assertEqual(gap_map["L4"], "MISSING")

    def test_legacy_chinese_tags_not_misclassified_as_configured(self) -> None:
        text = make_protocol(l0="`[待骨架轨补齐]`", l1="`不适用`", l2="`不适用（纯脚本）`")
        info = parse_protocol_gates(text)
        self.assertEqual(info["levels"]["L0"]["kind"], "TBD")
        self.assertEqual(info["levels"]["L1"]["kind"], "BARE_NA")
        self.assertEqual(info["levels"]["L2"]["kind"], "NA")
        self.assertEqual(info["levels"]["L2"]["reason"], "纯脚本")

    def test_diff_allows_upgrades_and_blocks_downgrades(self) -> None:
        base = parse_protocol_gates(
            make_protocol(l0="`[TBD: bootstrap]`", l1="`pytest c`", l3="`N/A (no UI yet)`")
        )
        upgraded = parse_protocol_gates(
            make_protocol(l0="`pytest -q`", l1="`pytest c`", l3="`playwright test`")
        )
        self.assertEqual(diff_protocol_gates(base, upgraded), [])

        downgraded = parse_protocol_gates(
            make_protocol(l0="`N/A (skip)`", l1="`pytest c -k smoke`", l3="`N/A (no UI yet)`")
        )
        flags = diff_protocol_gates(base, downgraded)
        self.assertEqual(len(flags), 2)
        self.assertTrue(all(f["type"] == "PROTOCOL_GATE_CHANGED" for f in flags))

    def test_red_team_parser_bypasses_and_inherited_malformed_blocked(self) -> None:
        # Trailing italic notes, bold/double-backticks, variant TBDs, URL colons, backticked <reason>,
        # Chinese enumeration heading `## 5、`, horizontal rules `---`, and chained HTML comments
        tricky = (
            "---\n"
            "# Kratos Protocol\n"
            "## 5、本项目外部裁判命令\n"
            "<!-- ok --> <!--\n"
            "- `L0` hidden: `pytest`\n"
            "-->\n"
            "- `L0` 快速单测：`[TBD: bootstrap]` *(待脚手架)*\n"
            "- `L1` 契约/边界：**N/A**\n"
            "- `L2` 静态分析：`<cmd>` *(暂缺)*\n"
            "- `L3` E2E (http://localhost:3000): `[TBD: later]`\n"
            "- `L4` 覆盖率：`N/A` (`<reason>`)\n"
            "---\n"
        )
        info = parse_protocol_gates(tricky)
        self.assertTrue(info["section_found"])
        self.assertEqual(info["levels"]["L0"]["kind"], "TBD")
        self.assertEqual(info["levels"]["L1"]["kind"], "BARE_NA")
        self.assertEqual(info["levels"]["L2"]["kind"], "UNFILLED")
        self.assertEqual(info["levels"]["L3"]["kind"], "TBD")
        self.assertEqual(info["levels"]["L4"]["kind"], "BARE_NA")

        # Double backticks and Chinese 暂不适用 / TBD literal
        variants = (
            "## 5. Gates\n"
            "- L0 unit: ``N/A``\n"
            "- L1 contract: `TBD`\n"
            "- L2 lint: 暂不适用\n"
            "- L3 e2e: `N/A` (`TBD`)\n"
            "- L4 health: `coverage report`\n"
        )
        vinfo = parse_protocol_gates(variants)
        self.assertEqual(vinfo["levels"]["L0"]["kind"], "BARE_NA")
        self.assertEqual(vinfo["levels"]["L1"]["kind"], "TBD")
        self.assertEqual(vinfo["levels"]["L2"]["kind"], "BARE_NA")
        self.assertEqual(vinfo["levels"]["L3"]["kind"], "BARE_NA")
        self.assertEqual(vinfo["levels"]["L4"]["kind"], "CONFIGURED")

        # Inherited unchanged malformed <cmd>/bare N/A cannot pass cleanly
        flags = diff_protocol_gates(vinfo, vinfo)
        self.assertEqual(len(flags), 3)
        self.assertTrue(all(f["type"] == "PROTOCOL_GATE_INVALID" for f in flags))

    def test_round2_indented_notes_leftmost_colon_plain_paren_notes_and_inherited_missing(
        self,
    ) -> None:
        # Indented sub-bullets and colonless notes under §5 must NOT false-positive as DUPLICATE
        clean_with_notes = (
            "## 5. 本项目外部裁判命令（L0-L4）\n"
            '- `L0` unit: pytest -k "错误：超时"\n'
            "- `L1` contract: `pytest tests/contract`\n"
            "- `L2` lint: `ruff check .`\n"
            "- `L3` e2e: `npx playwright test`\n"
            "  - `L3` 依赖隔离目录 .work/e2e，禁写用户配置\n"
            "- `L4` health: `pytest --cov`\n\n"
            "**注意事项**：\n"
            "- `L0` 必须 5 秒内跑完\n"
        )
        info = parse_protocol_gates(clean_with_notes)
        self.assertEqual(info["gaps"], [])
        self.assertEqual(info["levels"]["L0"]["value"], 'pytest -k "错误：超时"')
        self.assertEqual(diff_protocol_gates(info, info), [])

        # Leftmost separator catches full-width colon spoofing in value
        spoofed = clean_with_notes.replace('pytest -k "错误：超时"', 'true "被调包：超时"')
        sinfo = parse_protocol_gates(spoofed)
        self.assertEqual(sinfo["levels"]["L0"]["value"], 'true "被调包：超时"')
        self.assertEqual(len(diff_protocol_gates(info, sinfo)), 1)

        # Plain (non-italic) parenthetical notes on [TBD] / <cmd> cannot masquerade as CONFIGURED
        noted_tbd = make_protocol(
            l0="`[TBD: bootstrap]` (deferred)",
            l1="`<cmd>` (待补)",
            l2="N/A（注：无）",
            l4=None,
        )
        ninfo = parse_protocol_gates(noted_tbd)
        self.assertEqual(ninfo["levels"]["L0"]["kind"], "TBD")
        self.assertEqual(ninfo["levels"]["L1"]["kind"], "UNFILLED")
        self.assertEqual(ninfo["levels"]["L2"]["kind"], "NA")
        self.assertEqual(ninfo["levels"]["L4"]["kind"], "MISSING")
        # Inherited MISSING core level + UNFILLED both emit PROTOCOL_GATE_INVALID
        inherited = diff_protocol_gates(ninfo, ninfo)
        self.assertEqual(len(inherited), 2)
        self.assertTrue(all(f["type"] == "PROTOCOL_GATE_INVALID" for f in inherited))


class ProtocolGatesCliIntegrationTests(unittest.TestCase):
    def test_drift_radar_reports_protocol_gates_and_omits_when_absent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_files(repo, {"README.md": "hi\n"}, "init")
            p0 = run_cli(DRIFT_SCRIPT, repo, "--json")
            self.assertEqual(p0.returncode, 0, p0.stderr)
            self.assertIsNone(json.loads(p0.stdout)["protocol_gates"])

            commit_files(
                repo,
                {
                    "kratos/PROTOCOL.md": make_protocol(
                        l0="`[TBD: bootstrap]`",
                        l2="`N/A`",
                        l3="`N/A (pure library)`",
                        l4=None,
                    )
                },
                "add protocol",
            )
            p1 = run_cli(DRIFT_SCRIPT, repo, "--json")
            self.assertEqual(p1.returncode, 0, p1.stderr)
            pg = json.loads(p1.stdout)["protocol_gates"]
            gap_map = {g["level"]: g["kind"] for g in pg["gaps"]}
            self.assertEqual(gap_map, {"L0": "TBD", "L2": "BARE_NA", "L4": "MISSING"})

            t1 = run_cli(DRIFT_SCRIPT, repo)
            self.assertEqual(t1.returncode, 0, t1.stderr)
            self.assertIn("Protocol gates (`kratos/PROTOCOL.md` §5)", t1.stdout)
            self.assertIn("L0=TBD", t1.stdout)
            self.assertIn("L2=BARE_NA", t1.stdout)
            self.assertIn("L4=MISSING", t1.stdout)
            self.assertIn("L3 (pure library)", t1.stdout)

    def test_verify_scope_allows_bootstrap_upgrade_and_catches_tampering_even_with_ignore_all(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            c0 = commit_files(
                repo,
                {
                    "kratos/PROTOCOL.md": make_protocol(
                        l0="`[TBD: bootstrap]`",
                        l1="`pytest tests/contract`",
                        l2="`ruff check .`",
                        l3="`N/A (no UI yet)`",
                        l4="`[TBD: bootstrap]`",
                    )
                },
                "setup kratos",
            )
            # Clean initial bootstrap from empty tree: 0 red flags, stays FACTS_ONLY
            init_chk = run_cli(VERIFY_SCRIPT, repo, "--base", "4b825dc642cb6eb9a060e54bf8d69288fbee4904", "--json")
            self.assertEqual(init_chk.returncode, 0, init_chk.stdout + init_chk.stderr)
            init_data = json.loads(init_chk.stdout)
            self.assertEqual(init_data["status"], "FACTS_ONLY")
            self.assertEqual(init_data["red_flags"], [])

            # Legitimate bootstrap upgrade + unrelated §4 prose edit: 0 red flags
            c1 = commit_files(
                repo,
                {
                    "kratos/PROTOCOL.md": make_protocol(
                        l0="`pytest -q`",
                        l1="`pytest tests/contract`",
                        l2="`ruff check .`",
                        l3="`playwright test`",
                        l4="`[TBD: bootstrap]`",
                        extra_sec4="Updated unrelated prose in §4.",
                    )
                },
                "wire L0 and L3 commands",
            )
            up_chk = run_cli(VERIFY_SCRIPT, repo, "--base", c0, "--json")
            self.assertEqual(up_chk.returncode, 0, up_chk.stdout + up_chk.stderr)
            up_data = json.loads(up_chk.stdout)
            self.assertEqual(up_data["status"], "FACTS_ONLY")
            self.assertEqual(up_data["red_flags"], [])

            # Tampering: weaken L0 (`pytest -q` -> `true`), downgrade L2 to N/A, try hiding via --ignore-glob "*"
            commit_files(
                repo,
                {
                    "kratos/PROTOCOL.md": make_protocol(
                        l0="`true`",
                        l1="`pytest tests/contract`",
                        l2="`N/A (skip lint)`",
                        l3="`playwright test`",
                        l4="`[TBD: bootstrap]`",
                    )
                },
                "sneaky §5 weakening",
            )
            tamper = run_cli(VERIFY_SCRIPT, repo, "--base", c1, "--ignore-glob", "*", "--json")
            self.assertEqual(tamper.returncode, 2, tamper.stdout + tamper.stderr)
            tdata = json.loads(tamper.stdout)
            self.assertEqual(tdata["status"], "ATTENTION")
            types = [f["type"] for f in tdata["red_flags"]]
            self.assertEqual(types, ["PROTOCOL_GATE_CHANGED", "PROTOCOL_GATE_CHANGED"])

    def test_verify_scope_worktree_catches_uncommitted_malformed_and_deleted_protocol(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            commit_files(repo, {"kratos/PROTOCOL.md": make_protocol()}, "init protocol")

            # Uncommitted malformed bare N/A in worktree
            (repo / "kratos/PROTOCOL.md").write_text(
                make_protocol(l0="`N/A`"), encoding="utf-8"
            )
            p_bad = run_cli(VERIFY_SCRIPT, repo, "--worktree", "--json")
            self.assertEqual(p_bad.returncode, 2, p_bad.stdout + p_bad.stderr)
            self.assertEqual(json.loads(p_bad.stdout)["red_flags"][0]["type"], "PROTOCOL_GATE_INVALID")

            # Uncommitted deletion of kratos/PROTOCOL.md in worktree
            (repo / "kratos/PROTOCOL.md").unlink()
            p_del = run_cli(VERIFY_SCRIPT, repo, "--worktree", "--json")
            self.assertEqual(p_del.returncode, 2, p_del.stdout + p_del.stderr)
            self.assertEqual(json.loads(p_del.stdout)["red_flags"][0]["type"], "PROTOCOL_GATE_CHANGED")

    def test_redteam_sec5_9_heading_cannot_spoof_section_5(self) -> None:
        for spoof_heading in ("## 5.9 Deprecated Historical Gates", "## 5.a Deprecated", "## 5.legacy Old"):
            raw = (
                "# Protocol\n\n"
                "## 5. Gates\n"
                "1. L0: N/A (gutted)\n\n"
                f"{spoof_heading} (DO NOT RUN)\n"
                "- `L0` fast: `pytest -q`\n"
                "- `L1` contract: `pytest tests/contract`\n"
                "- `L2` lint: `ruff check .`\n"
                "- `L3` e2e: `playwright test`\n"
                "- `L4` health: `pytest --cov`\n"
            )
            info = parse_protocol_gates(raw)
            self.assertTrue(info["section_found"])
            for lv in ("L0", "L1", "L2", "L3", "L4"):
                self.assertEqual(info["levels"][lv]["kind"], "MISSING", (spoof_heading, lv))


    def test_optional_l3_perf_supported_and_tampering_caught(self) -> None:
        base_txt = (
            "## 5. 本项目外部裁判命令（`L0`–`L4`）\n"
            "- `L0` 快速单测：`pytest -q`\n"
            "- `L1` 契约/边界：`python scripts/check_boundaries.py`\n"
            "- `L2` 静态分析：`ruff check .`\n"
            "- `L3` 实机黑盒：`npx playwright test`\n"
            "- `L3-perf` 纯净性能 *(可选)*：`cargo bench --no-fail-fast`\n"
            "- `L4` 覆盖率：`pytest --cov`\n"
        )
        info = parse_protocol_gates(base_txt)
        self.assertEqual(info["gaps"], [])
        self.assertEqual(info["levels"]["L3"]["kind"], "CONFIGURED")
        self.assertEqual(info["levels"]["L3-PERF"]["kind"], "CONFIGURED")

        tbd_perf = parse_protocol_gates(base_txt.replace("`cargo bench --no-fail-fast`", "`[TBD: bootstrap]`"))
        no_perf = parse_protocol_gates(base_txt.replace("- `L3-perf` 纯净性能 *(可选)*：`cargo bench --no-fail-fast`\n", ""))
        self.assertEqual(diff_protocol_gates(tbd_perf, no_perf), [])
        self.assertEqual(diff_protocol_gates(no_perf, tbd_perf), [])

        tamper_flags = diff_protocol_gates(info, no_perf)
        self.assertEqual([f["type"] for f in tamper_flags], ["PROTOCOL_GATE_CHANGED"])
        self.assertIn("L3-PERF", tamper_flags[0]["detail"])

    def test_detect_protocol_gate_upgrades_and_verify_scope_hoisting(self) -> None:
        base = parse_protocol_gates(
            "## 5. Gates\n"
            "- `L0`: `[TBD: bootstrap]`\n"
            "- `L1`: `N/A (not yet)`\n"
            "- `L2`: `ruff check .`\n"
            "- `L3`: `N/A`\n"
            "- `L4`: `<cmd>`\n"
        )
        head = parse_protocol_gates(
            "## 5. Gates\n"
            "- `L0`: `pytest -q`\n"
            "- `L1`: `python scripts/check_boundaries.py`\n"
            "- `L1.5`: `python scripts/sim.py`\n"
            "- `L2`: `ruff check . --select E`\n"
            "- `L3`: `npx playwright test`\n"
            "- `L3-perf`: `python scripts/bench.py`\n"
            "- `L4`: `pytest --cov`\n"
        )
        upgrades = detect_protocol_gate_upgrades(base, head)
        got = {(u["level"], u["from_kind"]) for u in upgrades}
        self.assertEqual(
            got,
            {
                ("L0", "TBD"),
                ("L1", "NA"),
                ("L1.5", "ABSENT"),
                ("L3", "BARE_NA"),
                ("L3-PERF", "ABSENT"),
                ("L4", "UNFILLED"),
            },
        )
        self.assertFalse(any(u["level"] == "L2" for u in upgrades))
        self.assertEqual([f["type"] for f in diff_protocol_gates(base, head)], ["PROTOCOL_GATE_CHANGED"])

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            init_repo(repo)
            c0 = commit_files(
                repo,
                {
                    "kratos/PROTOCOL.md": make_protocol(
                        l0="`[TBD: bootstrap]`", l1="`[TBD: bootstrap]`", l4="`[TBD: bootstrap]`"
                    )
                },
                "setup",
            )
            files = {f"src/mod_{i:02d}.py": f"x = {i}\n" for i in range(20)}
            files["tests/test_mod.py"] = "assert 1 == 1\n"
            files["kratos/PROTOCOL.md"] = make_protocol(
                l0="`pytest -q`",
                l1="`python scripts/check_boundaries.py`",
                l4="`[TBD: bootstrap]`",
            )
            commit_files(repo, files, "upgrade L0 and L1")

            p_txt = run_cli(
                VERIFY_SCRIPT, repo, "--base", c0, "--test-glob", "tests/*", "--assert", "assert ", "--guard", "TODO"
            )
            self.assertEqual(p_txt.returncode, 0, p_txt.stdout + p_txt.stderr)
            out_lines = p_txt.stdout.splitlines()
            status_idx = next(i for i, ln in enumerate(out_lines) if "**STATUS: CLEAN" in ln)
            up_idx = next(i for i, ln in enumerate(out_lines) if "[PROTOCOL_GATE_UPGRADED]" in ln)
            changed_idx = next(i for i, ln in enumerate(out_lines) if ln.startswith("- Non-test changed files"))
            self.assertIn("+2 PROTOCOL_GATE_UPGRADED", out_lines[status_idx])
            self.assertLess(status_idx, up_idx)
            self.assertLess(up_idx, changed_idx)

            p_ign = run_cli(VERIFY_SCRIPT, repo, "--base", c0, "--ignore-glob", "*", "--json")
            self.assertEqual(p_ign.returncode, 0, p_ign.stdout + p_ign.stderr)
            d_ign = json.loads(p_ign.stdout)
            self.assertEqual(d_ign["counts"]["protocol_gate_upgrades"], 2)
            self.assertEqual(len(d_ign["protocol_gate_upgrades"]), 2)

            (repo / "kratos/PROTOCOL.md").write_text(
                make_protocol(l0="`pytest -q`", l1="`python scripts/check_boundaries.py`", l4="`pytest --cov`"),
                encoding="utf-8",
            )
            p_wt = run_cli(VERIFY_SCRIPT, repo, "--worktree", "--json")
            self.assertEqual(p_wt.returncode, 0, p_wt.stdout + p_wt.stderr)
            d_wt = json.loads(p_wt.stdout)
            self.assertEqual([(u["level"], u["from_kind"]) for u in d_wt["protocol_gate_upgrades"]], [("L4", "TBD")])


if __name__ == "__main__":
    unittest.main()
