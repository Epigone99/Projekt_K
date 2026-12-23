#!/usr/bin/env python3
"""Pure stdlib unittest CLI runner and infrastructure verifier for Project_K E2E suite."""

import argparse
import ast
import io
import json
from pathlib import Path
import py_compile
import sys
import traceback
import unittest
from typing import Any, Dict, List, Optional, Sequence, Tuple

E2E_DIR = Path(__file__).resolve().parent
REPO_ROOT = E2E_DIR.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.e2e.isolation import HostPollutionGuard, IsolatedProjectKTestCase  # noqa: E402
from tests.e2e.registry import (  # noqa: E402
    FEATURE_CATALOG,
    collect_e2e_tests,
    iter_test_cases,
)

MANDATORY_TEST_INFRA_HEADINGS = (
    "## Test Philosophy",
    "## Feature Inventory",
    "## Test Architecture",
    "## Real-World Application Scenarios (Tier 4)",
    "## Coverage Thresholds",
)

THRESHOLDS = {
    "tier_1_total": 155,
    "tier_2_total": 155,
    "tier_3_total": 31,
    "tier_4_total": 16,
    "tier_1_per_feature": 5,
    "tier_2_per_feature": 5,
    "tier_3_per_feature": 1,
    "tier_4_per_feature": 1,
}


def discover_tier_suite() -> unittest.TestSuite:
    loader = unittest.TestLoader()
    return loader.discover(start_dir=str(E2E_DIR), pattern="test_tier*.py", top_level_dir=str(REPO_ROOT))


def _check_thresholds(collected: Dict[str, Any]) -> Tuple[bool, List[str]]:
    errors: List[str] = []
    counts = collected["counts"]
    matrix = collected["matrix"]

    if counts["tier_1"] < THRESHOLDS["tier_1_total"]:
        errors.append(f"Tier 1 count {counts['tier_1']} < {THRESHOLDS['tier_1_total']}")
    if counts["tier_2"] < THRESHOLDS["tier_2_total"]:
        errors.append(f"Tier 2 count {counts['tier_2']} < {THRESHOLDS['tier_2_total']}")
    if counts["tier_3"] < THRESHOLDS["tier_3_total"]:
        errors.append(f"Tier 3 count {counts['tier_3']} < {THRESHOLDS['tier_3_total']}")
    if counts["tier_4"] < THRESHOLDS["tier_4_total"]:
        errors.append(f"Tier 4 count {counts['tier_4']} < {THRESHOLDS['tier_4_total']}")

    for fid in FEATURE_CATALOG:
        c1 = len(matrix[fid][1])
        c2 = len(matrix[fid][2])
        c3 = len(matrix[fid][3])
        c4 = len(matrix[fid][4])
        if c1 < THRESHOLDS["tier_1_per_feature"]:
            errors.append(f"{fid}: Tier 1 count {c1} < {THRESHOLDS['tier_1_per_feature']}")
        if c2 < THRESHOLDS["tier_2_per_feature"]:
            errors.append(f"{fid}: Tier 2 count {c2} < {THRESHOLDS['tier_2_per_feature']}")
        if c3 < THRESHOLDS["tier_3_per_feature"]:
            errors.append(f"{fid}: Tier 3 count {c3} < {THRESHOLDS['tier_3_per_feature']}")
        if c4 < THRESHOLDS["tier_4_per_feature"]:
            errors.append(f"{fid}: Tier 4 count {c4} < {THRESHOLDS['tier_4_per_feature']}")

    return len(errors) == 0, errors


def _audit_tier_test_ast(path: Path) -> List[str]:
    issues: List[str] = []
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))

    for node in ast.walk(tree):
        # Reject bare except: pass or except ...: pass
        if isinstance(node, ast.ExceptHandler):
            if all(isinstance(stmt, (ast.Pass, ast.Continue)) for stmt in node.body):
                issues.append(
                    f"{path.name}:{node.lineno}: forbidden exception-swallowing except handler"
                )
        # Reject @unittest.skip / skipIf / skipUnless decorators
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for dec in node.decorator_list:
                dec_name = ""
                if isinstance(dec, ast.Name):
                    dec_name = dec.id
                elif isinstance(dec, ast.Attribute):
                    dec_name = dec.attr
                elif isinstance(dec, ast.Call):
                    if isinstance(dec.func, ast.Name):
                        dec_name = dec.func.id
                    elif isinstance(dec.func, ast.Attribute):
                        dec_name = dec.func.attr
                if dec_name in {"skip", "skipIf", "skipUnless"}:
                    issues.append(
                        f"{path.name}:{node.lineno}: forbidden skip decorator @{dec_name}"
                    )
        # Reject self.skipTest(...) and Path.home() in tier tests
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                if node.func.attr == "skipTest":
                    issues.append(
                        f"{path.name}:{node.lineno}: forbidden skipTest() call"
                    )
                if (
                    node.func.attr == "home"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "Path"
                ):
                    issues.append(
                        f"{path.name}:{node.lineno}: forbidden Path.home() call outside isolation.py"
                    )
    return issues


def cmd_list(args: argparse.Namespace) -> int:
    suite = discover_tier_suite()
    collected = collect_e2e_tests(suite)
    selected_features = set(args.feature or [])
    matrix_out: Dict[str, Dict[str, int]] = {}
    for fid in FEATURE_CATALOG:
        if selected_features and fid not in selected_features:
            continue
        matrix_out[fid] = {
            "tier_1": len(collected["matrix"][fid][1]),
            "tier_2": len(collected["matrix"][fid][2]),
            "tier_3": len(collected["matrix"][fid][3]),
            "tier_4": len(collected["matrix"][fid][4]),
        }

    thresholds_ok, threshold_errors = _check_thresholds(collected)
    payload = {
        "status": "ok" if thresholds_ok else "threshold_error",
        "counts": collected["counts"],
        "thresholds": THRESHOLDS,
        "thresholds_ok": thresholds_ok,
        "threshold_errors": threshold_errors,
        "feature_matrix": matrix_out,
        "tests": [
            {
                "id": r["id"],
                "tier": r["tier"],
                "features": r["features"],
                "scenario_id": r["scenario_id"],
            }
            for r in collected["records"]
            if not selected_features or any(f in selected_features for f in r["features"])
        ],
    }
    if args.count:
        payload.pop("tests", None)

    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        c = collected["counts"]
        print(
            f"Project_K E2E Inventory: total={c['total']} | "
            f"T1={c['tier_1']} | T2={c['tier_2']} | T3={c['tier_3']} | T4={c['tier_4']}"
        )
        print(f"Thresholds OK: {thresholds_ok}")
        for fid, row in matrix_out.items():
            print(
                f"  {fid:<8} T1={row['tier_1']:<2} T2={row['tier_2']:<2} "
                f"T3={row['tier_3']:<2} T4={row['tier_4']:<2}  {FEATURE_CATALOG[fid]}"
            )
        if threshold_errors:
            print("Threshold errors:")
            for err in threshold_errors:
                print(f"  - {err}")
    return 0 if thresholds_ok else 1


def cmd_verify_infra(args: argparse.Namespace) -> int:
    pollution_before = HostPollutionGuard.snapshot()
    checks: Dict[str, Any] = {}
    errors: List[str] = []

    # 1. Compile check all .py files under tests/e2e/
    py_files = sorted(E2E_DIR.glob("*.py"))
    compile_errors: List[str] = []
    for pf in py_files:
        try:
            py_compile.compile(str(pf), doraise=True)
        except Exception as exc:
            compile_errors.append(f"{pf.name}: {exc}")
    checks["py_compile"] = {"files": len(py_files), "errors": compile_errors}
    errors.extend(compile_errors)

    # 2. Validate TEST_INFRA.md headings and all 31 feature IDs
    infra_doc = REPO_ROOT / "TEST_INFRA.md"
    doc_errors: List[str] = []
    if not infra_doc.exists():
        doc_errors.append("TEST_INFRA.md does not exist")
    else:
        text = infra_doc.read_text(encoding="utf-8")
        for heading in MANDATORY_TEST_INFRA_HEADINGS:
            if heading not in text:
                doc_errors.append(f"TEST_INFRA.md missing heading: {heading}")
        for fid in FEATURE_CATALOG:
            if fid not in text:
                doc_errors.append(f"TEST_INFRA.md missing feature ID: {fid}")
    checks["test_infra_md"] = {"ok": len(doc_errors) == 0, "errors": doc_errors}
    errors.extend(doc_errors)

    # 3. Discover tier tests, validate @e2e_test, IsolatedProjectKTestCase inheritance, and thresholds
    tier_errors: List[str] = []
    collected: Optional[Dict[str, Any]] = None
    try:
        suite = discover_tier_suite()
        for case in iter_test_cases(suite):
            if not isinstance(case, IsolatedProjectKTestCase):
                tier_errors.append(
                    f"{case.id()} does not inherit IsolatedProjectKTestCase"
                )
        collected = collect_e2e_tests(suite)
        thresholds_ok, th_errs = _check_thresholds(collected)
        if not thresholds_ok:
            tier_errors.extend(th_errs)
    except Exception as exc:
        tier_errors.append(f"Discovery/collection error: {exc}")
    checks["tier_discovery"] = {
        "ok": len(tier_errors) == 0,
        "counts": collected["counts"] if collected else {},
        "errors": tier_errors,
    }
    errors.extend(tier_errors)

    # 4. AST anti-cheating audit on test_tier*.py
    ast_errors: List[str] = []
    for tf in sorted(E2E_DIR.glob("test_tier*.py")):
        ast_errors.extend(_audit_tier_test_ast(tf))
    checks["ast_audit"] = {"ok": len(ast_errors) == 0, "errors": ast_errors}
    errors.extend(ast_errors)

    # 5. Execute test_infra_selfcheck.py
    loader = unittest.TestLoader()
    self_suite = loader.discover(
        start_dir=str(E2E_DIR), pattern="test_infra_selfcheck.py", top_level_dir=str(REPO_ROOT)
    )
    stream = io.StringIO()
    runner = unittest.TextTestRunner(
        stream=stream, verbosity=2 if args.verbose else 1, failfast=args.failfast
    )
    self_res = runner.run(self_suite)
    self_failures = [
        f"{test.id()}: {tb.strip().splitlines()[-1] if tb.strip() else ''}"
        for test, tb in (self_res.failures + self_res.errors)
    ]
    self_ok = (
        self_res.testsRun > 0
        and len(self_res.failures) == 0
        and len(self_res.errors) == 0
        and len(self_res.skipped) == 0
    )
    if not self_ok:
        errors.extend(self_failures or ["test_infra_selfcheck ran 0 tests or skipped"])
    checks["selfcheck"] = {
        "ok": self_ok,
        "total": self_res.testsRun,
        "failures": len(self_res.failures),
        "errors": len(self_res.errors),
        "skipped": len(self_res.skipped),
        "details": self_failures,
    }

    # 6. Host pollution guard
    pollution_clean = True
    try:
        HostPollutionGuard.assert_no_host_pollution(
            pollution_before, context="run_e2e --verify-infra"
        )
    except AssertionError as exc:
        pollution_clean = False
        errors.append(str(exc))
    checks["host_pollution_clean"] = pollution_clean

    ok = len(errors) == 0 and pollution_clean
    report = {
        "status": "ok" if ok else "failed",
        "exit_code": 0 if ok else 1,
        "host_pollution_clean": pollution_clean,
        "checks": checks,
        "errors": errors,
    }
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"E2E --verify-infra status: {report['status'].upper()}")
        print(
            f"  py_compile={len(py_files)} files | TEST_INFRA.md={'OK' if not doc_errors else 'FAIL'} | "
            f"tiers={checks['tier_discovery'].get('counts', {})} | "
            f"selfcheck={self_res.testsRun} tests ({'OK' if self_ok else 'FAIL'}) | "
            f"host_pollution_clean={pollution_clean}"
        )
        if errors:
            print("Errors:")
            for e in errors:
                print(f"  - {e}")
    return 0 if ok else 1


def _run_selected_tiers(args: argparse.Namespace) -> int:
    selected_tiers: List[int] = []
    if args.all or (args.tier and "all" in args.tier):
        selected_tiers = [1, 2, 3, 4]
    elif args.tier:
        for t in args.tier:
            val = int(t)
            if val not in selected_tiers:
                selected_tiers.append(val)
        selected_tiers.sort()

    selected_features = list(args.feature or [])
    pollution_before = HostPollutionGuard.snapshot()

    suite = discover_tier_suite()
    collected = collect_e2e_tests(suite)

    tiers_report: Dict[str, Dict[str, int]] = {}
    all_failures: List[Dict[str, Any]] = []
    total_run = 0
    total_passed = 0
    total_failed = 0
    total_errors = 0
    total_skipped = 0

    for tier in selected_tiers:
        tier_cases = []
        for rec in collected["tier_tests"][tier]:
            if selected_features and not any(f in selected_features for f in rec["features"]):
                continue
            tier_cases.append(rec)

        tier_suite = unittest.TestSuite([r["case"] for r in tier_cases])
        meta_by_id = {r["id"]: r for r in tier_cases}

        stream = io.StringIO() if args.json else sys.stdout
        runner = unittest.TextTestRunner(
            stream=stream,
            verbosity=2 if args.verbose else 1,
            failfast=args.failfast,
        )
        if not args.json:
            print(f"\n=== Running Tier {tier} ({len(tier_cases)} tests) ===")
        res = runner.run(tier_suite)

        failed_n = len(res.failures)
        error_n = len(res.errors)
        skipped_n = len(res.skipped)
        run_n = res.testsRun
        passed_n = max(0, run_n - failed_n - error_n - skipped_n)

        tiers_report[str(tier)] = {
            "total": run_n,
            "passed": passed_n,
            "failed": failed_n,
            "errors": error_n,
            "skipped": skipped_n,
        }
        total_run += run_n
        total_passed += passed_n
        total_failed += failed_n
        total_errors += error_n
        total_skipped += skipped_n

        for kind, items in (("failure", res.failures), ("error", res.errors)):
            for test, tb in items:
                meta = meta_by_id.get(test.id(), {})
                tb_lines = [ln for ln in tb.strip().splitlines() if ln.strip()]
                all_failures.append(
                    {
                        "id": test.id(),
                        "kind": kind,
                        "tier": meta.get("tier", tier),
                        "features": meta.get("features", []),
                        "traceback_tail": "\n".join(tb_lines[-6:]),
                    }
                )
        if args.failfast and (failed_n > 0 or error_n > 0):
            break

    pollution_clean = True
    try:
        HostPollutionGuard.assert_no_host_pollution(
            pollution_before, context="run_e2e"
        )
    except AssertionError as exc:
        pollution_clean = False
        all_failures.append(
            {
                "id": "HostPollutionGuard",
                "kind": "error",
                "tier": 0,
                "features": [],
                "traceback_tail": str(exc),
            }
        )

    ok = (
        total_run > 0
        and total_failed == 0
        and total_errors == 0
        and total_skipped == 0
        and pollution_clean
    )
    exit_code = 0 if ok else 1
    report = {
        "status": "passed" if ok else "failed",
        "exit_code": exit_code,
        "selected_tiers": selected_tiers,
        "selected_features": selected_features,
        "tiers": tiers_report,
        "totals": {
            "total": total_run,
            "passed": total_passed,
            "failed": total_failed,
            "errors": total_errors,
            "skipped": total_skipped,
        },
        "host_pollution_clean": pollution_clean,
        "failures": all_failures,
    }
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"\nSummary: status={report['status'].upper()} | "
            f"total={total_run} passed={total_passed} failed={total_failed} "
            f"errors={total_errors} skipped={total_skipped} | "
            f"host_pollution_clean={pollution_clean}"
        )
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_e2e.py",
        description="Project_K Opaque-Box 4-Tier E2E Test Runner",
    )
    parser.add_argument(
        "--tier",
        action="append",
        choices=["1", "2", "3", "4", "all"],
        help="Tier(s) to execute (1, 2, 3, 4, or all)",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Run all tiers sequentially (1 -> 2 -> 3 -> 4)",
    )
    parser.add_argument(
        "--feature",
        action="append",
        help="Filter tests by feature ID (e.g. F-R1-08)",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List all @e2e_test tests and 31-feature matrix without running",
    )
    parser.add_argument(
        "--count",
        action="store_true",
        help="Show tier and per-feature test counts without running",
    )
    parser.add_argument(
        "--verify-infra",
        action="store_true",
        help="Run non-destructive E2E harness, AST audit, and self-checks",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON report to stdout",
    )
    parser.add_argument(
        "--failfast",
        action="store_true",
        help="Stop on first test failure",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Verbose unittest output",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.feature:
        invalid = [f for f in args.feature if f not in FEATURE_CATALOG]
        if invalid:
            parser.error(f"Unknown feature ID(s): {', '.join(invalid)}")

    if args.verify_infra:
        return cmd_verify_infra(args)

    if args.list or args.count:
        return cmd_list(args)

    if not args.all and not args.tier:
        parser.print_usage(sys.stderr)
        return 2

    return _run_selected_tiers(args)


if __name__ == "__main__":
    raise SystemExit(main())
