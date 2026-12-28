#!/usr/bin/env python3
"""Zero-dependency parallel unittest runner for the Kratos plugin test suite.

Design invariants:
- Pure Python standard library (`concurrent.futures.ProcessPoolExecutor` + `unittest`).
- Individual test-method granularity with heavy-first (LPT) scheduling to eliminate
  single-file stragglers (e.g. `test_kratos_ctl.py`) across moderate worker counts.
- Fail-loud on zero discovered tests, import/load errors (`_FailedTest`), worker crashes,
  unexpected successes, or silent zero-execution tests.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import io
import os
from pathlib import Path
import sys
import time
import unittest

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent

# Fast pure-static/in-memory modules suitable for doc-only L0 checks (< 3s).
FAST_MODULES: tuple[str, ...] = (
    "test_plugin_hygiene",
    "test_run_tests",
)

# Longest-processing-time (LPT) scheduling priority: heaviest module prefixes start first.
_MODULE_PRIORITY_PREFIXES: tuple[tuple[str, int], ...] = (
    ("test_kratos_ctl", 0),
    ("test_verify_scope_locks_plan", 1),
    ("test_verify_scope_locked", 2),
    ("test_verify_scope", 3),
    ("test_drift_radar", 4),
    ("test_submit_feedback", 5),
    ("test_protocol_gates", 6),
    ("test_kratos_hook", 7),
    ("test_plugin_hygiene", 8),
    ("test_run_tests", 9),
)

_HEAVY_METHOD_PREFIXES: tuple[str, ...] = (
    "test_redteam_",
    "test_preflight_",
    "test_full_",
)


def default_worker_count() -> int:
    """Choose a moderate worker count (1 per physical core up to 6; <=4 on 4-vCPU CI)."""
    env_val = os.environ.get("KRATOS_TEST_JOBS", "").strip()
    if env_val.isdigit() and int(env_val) >= 1:
        return int(env_val)
    cpus = os.cpu_count() or 2
    if cpus <= 4:
        return max(1, cpus)
    return min(6, max(2, cpus // 2))


def _ensure_paths(start_dir: str, repo_root: str) -> None:
    sys.dont_write_bytecode = True
    for p in (repo_root, start_dir):
        if p and p not in sys.path:
            sys.path.insert(0, p)


def _init_worker(start_dir: str, repo_root: str) -> None:
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    _ensure_paths(start_dir, repo_root)


def _format_failure_details(result: unittest.TestResult) -> list[str]:
    details: list[str] = []
    for test, tb in result.errors:
        details.append(f"ERROR: {test.id()}\n{tb.rstrip()}")
    for test, tb in result.failures:
        details.append(f"FAIL: {test.id()}\n{tb.rstrip()}")
    for test in result.unexpectedSuccesses:
        details.append(f"UNEXPECTED SUCCESS: {test.id()}")
    return details


def _run_one_test(task: tuple[str, str, str]) -> dict[str, object]:
    start_dir, repo_root, test_id = task
    _ensure_paths(start_dir, repo_root)
    t0 = time.perf_counter()
    loader = unittest.TestLoader()
    result = unittest.TestResult()
    try:
        suite = loader.loadTestsFromName(test_id)
        suite.run(result)
    except BaseException as exc:  # pragma: no cover - defensive worker guard
        elapsed = time.perf_counter() - t0
        return {
            "id": test_id,
            "elapsed": elapsed,
            "tests_run": 0,
            "ok": False,
            "skipped": 0,
            "errors": 1,
            "failures": 0,
            "details": [f"WORKER ERROR loading {test_id}: {exc!r}"],
        }

    elapsed = time.perf_counter() - t0
    details = _format_failure_details(result)
    errors = len(result.errors)
    failures = len(result.failures) + len(result.unexpectedSuccesses)
    if result.testsRun == 0 and errors == 0 and failures == 0:
        errors = 1
        details.append(f"ZERO TESTS EXECUTED for target: {test_id}")

    return {
        "id": test_id,
        "elapsed": elapsed,
        "tests_run": result.testsRun,
        "ok": (errors == 0 and failures == 0 and result.testsRun > 0),
        "skipped": len(result.skipped),
        "errors": errors,
        "failures": failures,
        "details": details,
    }


def _collect_tests(
    suite: unittest.TestSuite,
    test_ids: list[str],
    load_errors: list[dict[str, object]],
) -> None:
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            _collect_tests(item, test_ids, load_errors)
            continue
        if type(item).__name__ == "_FailedTest":
            res = unittest.TestResult()
            unittest.TestSuite([item]).run(res)
            load_errors.append(
                {
                    "id": item.id(),
                    "elapsed": 0.0,
                    "tests_run": max(1, res.testsRun),
                    "ok": False,
                    "skipped": 0,
                    "errors": max(1, len(res.errors)),
                    "failures": len(res.failures),
                    "details": _format_failure_details(res) or [f"LOAD ERROR: {item.id()}"],
                }
            )
            continue
        test_ids.append(item.id())


def _sort_key(test_id: str) -> tuple[int, int, str]:
    mod = test_id.split(".", 1)[0]
    mod_prio = 99
    for prefix, prio in _MODULE_PRIORITY_PREFIXES:
        if mod == prefix or mod.startswith(f"{prefix}_"):
            mod_prio = prio
            break
    method = test_id.rsplit(".", 1)[-1]
    method_prio = 0 if method.startswith(_HEAVY_METHOD_PREFIXES) else 1
    return (mod_prio, method_prio, test_id)


def discover_tests(
    start_dir: Path,
    repo_root: Path,
    pattern: str,
    targets: list[str],
    fast_only: bool,
) -> tuple[list[str], list[dict[str, object]]]:
    _ensure_paths(str(start_dir), str(repo_root))
    loader = unittest.TestLoader()
    test_ids: list[str] = []
    load_errors: list[dict[str, object]] = []

    effective_targets = list(targets)
    if fast_only and not effective_targets:
        effective_targets = [
            m for m in FAST_MODULES if (start_dir / f"{m}.py").is_file()
        ]

    if effective_targets:
        for target in effective_targets:
            mod_name = target
            if mod_name.endswith(".py"):
                mod_name = Path(mod_name).stem
            try:
                suite = loader.loadTestsFromName(mod_name)
                _collect_tests(suite, test_ids, load_errors)
            except BaseException as exc:
                load_errors.append(
                    {
                        "id": target,
                        "elapsed": 0.0,
                        "tests_run": 0,
                        "ok": False,
                        "skipped": 0,
                        "errors": 1,
                        "failures": 0,
                        "details": [f"LOAD ERROR ({target}): {exc!r}"],
                    }
                )
    else:
        suite = loader.discover(
            start_dir=str(start_dir),
            pattern=pattern,
            top_level_dir=str(start_dir),
        )
        _collect_tests(suite, test_ids, load_errors)

    deduped = list(dict.fromkeys(test_ids))
    deduped.sort(key=_sort_key)
    return deduped, load_errors


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Parallel stdlib unittest runner for Kratos plugin tests."
    )
    parser.add_argument(
        "targets",
        nargs="*",
        help="Optional test module, class, or method names (default: discover all).",
    )
    parser.add_argument(
        "--fast",
        action="store_true",
        help="Run only fast L0 static/in-memory modules (doc/wiring hygiene + runner self-tests).",
    )
    parser.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=default_worker_count(),
        help="Max parallel worker processes (default: moderate host-safe count, env KRATOS_TEST_JOBS).",
    )
    parser.add_argument(
        "--start-dir",
        type=Path,
        default=TESTS_DIR,
        help="Directory to discover tests from (default: tests/).",
    )
    parser.add_argument(
        "-p",
        "--pattern",
        default="test_*.py",
        help="Discovery filename pattern (default: test_*.py).",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List discovered test IDs and exit without executing.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print per-test completion status and timings.",
    )
    return parser


def main(argv: list[str] | None = None, *, stream: io.TextIOBase | None = None) -> int:
    out = stream if stream is not None else sys.stdout
    parser = build_parser()
    args = parser.parse_args(argv)
    start_dir = args.start_dir.resolve()
    repo_root = REPO_ROOT if start_dir == TESTS_DIR else start_dir.parent

    if not start_dir.is_dir():
        print(f"[kratos-tests] ERROR: start directory does not exist: {start_dir}", file=out)
        return 1

    test_ids, load_errors = discover_tests(
        start_dir=start_dir,
        repo_root=repo_root,
        pattern=args.pattern,
        targets=args.targets,
        fast_only=args.fast,
    )

    if args.list:
        for tid in test_ids:
            print(tid, file=out)
        if load_errors:
            for err in load_errors:
                for line in err["details"]:  # type: ignore[union-attr]
                    print(line, file=out)
            return 1
        return 0 if test_ids else 1

    if not test_ids and not load_errors:
        print(f"[kratos-tests] ERROR: discovered 0 tests in {start_dir}", file=out)
        return 1

    jobs = max(1, min(args.jobs, max(1, len(test_ids))))
    t_start = time.perf_counter()
    print(
        f"[kratos-tests] Running {len(test_ids)} tests across {jobs} worker(s)...",
        file=out,
        flush=True,
    )

    results: list[dict[str, object]] = list(load_errors)
    tasks = [(str(start_dir), str(repo_root), tid) for tid in test_ids]

    if jobs == 1:
        for task in tasks:
            rec = _run_one_test(task)
            results.append(rec)
            if args.verbose or not rec["ok"]:
                tag = "PASS" if rec["ok"] else "FAIL"
                print(
                    f"  [{tag} {rec['elapsed']:6.2f}s] {rec['id']}",
                    file=out,
                    flush=True,
                )
    else:
        with ProcessPoolExecutor(
            max_workers=jobs,
            initializer=_init_worker,
            initargs=(str(start_dir), str(repo_root)),
        ) as pool:
            future_map = {pool.submit(_run_one_test, task): task[2] for task in tasks}
            for fut in as_completed(future_map):
                tid = future_map[fut]
                try:
                    rec = fut.result()
                except BaseException as exc:
                    rec = {
                        "id": tid,
                        "elapsed": 0.0,
                        "tests_run": 0,
                        "ok": False,
                        "skipped": 0,
                        "errors": 1,
                        "failures": 0,
                        "details": [f"WORKER CRASH on {tid}: {exc!r}"],
                    }
                results.append(rec)
                if args.verbose or not rec["ok"]:
                    tag = "PASS" if rec["ok"] else "FAIL"
                    print(
                        f"  [{tag} {rec['elapsed']:6.2f}s] {rec['id']}",
                        file=out,
                        flush=True,
                    )

    total_elapsed = time.perf_counter() - t_start
    total_run = sum(int(r["tests_run"]) for r in results)
    total_errors = sum(int(r["errors"]) for r in results)
    total_failures = sum(int(r["failures"]) for r in results)
    total_skipped = sum(int(r["skipped"]) for r in results)

    failed_recs = [r for r in results if not r["ok"]]
    if failed_recs:
        print("\n" + "=" * 70, file=out)
        for rec in failed_recs:
            for block in rec["details"]:  # type: ignore[union-attr]
                print(block, file=out)
                print("-" * 70, file=out)

    slowest = sorted(
        (r for r in results if float(r["elapsed"]) > 0.0),
        key=lambda r: float(r["elapsed"]),
        reverse=True,
    )[:5]
    if slowest and total_elapsed >= 2.0:
        print("[kratos-tests] Slowest tests:", file=out)
        for rec in slowest:
            print(f"  {float(rec['elapsed']):6.2f}s  {rec['id']}", file=out)

    status = "OK" if (not failed_recs and total_run > 0) else "FAILED"
    extra: list[str] = []
    if total_failures:
        extra.append(f"failures={total_failures}")
    if total_errors:
        extra.append(f"errors={total_errors}")
    if total_skipped:
        extra.append(f"skipped={total_skipped}")
    extra_str = f" ({', '.join(extra)})" if extra else ""
    print(
        f"[kratos-tests] Ran {total_run} tests in {total_elapsed:.2f}s "
        f"({jobs} worker(s)) -- {status}{extra_str}",
        file=out,
        flush=True,
    )
    return 0 if status == "OK" else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(errors="replace")
    raise SystemExit(main())
