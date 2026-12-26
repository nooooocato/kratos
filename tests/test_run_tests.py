#!/usr/bin/env python3
"""Positive and negative self-tests for `tests/run_tests.py`."""

from __future__ import annotations

import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import run_tests  # noqa: E402


class RunTestsSelfTests(unittest.TestCase):
    def test_passing_suite_serial_and_cli_parallel(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "test_ok.py").write_text(
                "import unittest\n"
                "class OkTests(unittest.TestCase):\n"
                "    def test_a(self): self.assertEqual(1 + 1, 2)\n"
                "    def test_b(self): self.assertTrue(True)\n"
                "    def test_c(self): self.assertIn('x', 'xyz')\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            rc_serial = run_tests.main(["--start-dir", str(root), "--jobs", "1"], stream=buf)
            self.assertEqual(rc_serial, 0, buf.getvalue())
            self.assertIn("Ran 3 tests", buf.getvalue())
            self.assertIn("-- OK", buf.getvalue())

            # Subprocess smoke test exercises real multiprocessing (`spawn` on Windows).
            proc = subprocess.run(
                [sys.executable, "-B", str(TESTS_DIR / "run_tests.py"), "--start-dir", str(root), "--jobs", "2"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("Ran 3 tests", proc.stdout)
            self.assertIn("2 worker(s)", proc.stdout)

    def test_failing_assertion_exits_nonzero_and_prints_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "test_fail.py").write_text(
                "import unittest\n"
                "class FailTests(unittest.TestCase):\n"
                "    def test_pass(self): self.assertEqual(2, 2)\n"
                "    def test_boom(self): self.assertEqual(1, 999, 'expected mismatch sentinel')\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            rc = run_tests.main(["--start-dir", str(root), "--jobs", "1"], stream=buf)
            out = buf.getvalue()
            self.assertEqual(rc, 1, out)
            self.assertIn("FAILED", out)
            self.assertIn("expected mismatch sentinel", out)

    def test_broken_import_fails_loud_never_silent_green(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "test_broken_import.py").write_text(
                "import definitely_nonexistent_module_kratos_sentinel\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            rc = run_tests.main(["--start-dir", str(root), "--jobs", "1"], stream=buf)
            out = buf.getvalue()
            self.assertEqual(rc, 1, out)
            self.assertIn("definitely_nonexistent_module_kratos_sentinel", out)

    def test_zero_discovered_tests_fails_loud(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            buf = io.StringIO()
            rc = run_tests.main(["--start-dir", td, "--jobs", "1"], stream=buf)
            self.assertEqual(rc, 1, buf.getvalue())
            self.assertIn("discovered 0 tests", buf.getvalue())

    def test_list_and_fast_filter(self) -> None:
        buf = io.StringIO()
        rc = run_tests.main(["--fast", "--list"], stream=buf)
        out = buf.getvalue()
        self.assertEqual(rc, 0, out)
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        self.assertTrue(any(ln.startswith("test_plugin_hygiene.") for ln in lines), out)
        self.assertFalse(any(ln.startswith("test_kratos_ctl.") for ln in lines), out)


if __name__ == "__main__":
    unittest.main()
