#!/usr/bin/env python3
"""Validate current-run CrowdIntel evidence; missing or empty evidence fails."""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

BUDGETS_NS = {
    "consumable pool lookup+copy": 10_000,
    "decision+pool+mock-submit": 20_000,
    "decision+pool+layers+mock-submit": 25_000,
    "decision+inline-sign+mock-submit": 500_000,
    "sign only (Keccak+ECDSA)": 500_000,
    "bayes posterior update": 1_000,
    "bayes posterior read": 1_000,
}
REQUIRED_ENGINE_METRICS = {
    "decision+pool+mock-submit",
    "decision+pool+layers+mock-submit",
    "decision+inline-sign+mock-submit",
}
NATIVE_VARIANTS = ("gcc-release-ON", "clang-release-ON", "gcc-offline-OFF")
EXPECTED_NATIVE_TESTS = 41
SANITIZER_VARIANTS = ("san-asan-ubsan", "san-tsan")


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_ctest(path: Path, *, expected_tests: int | None = None) -> dict:
    root = ET.parse(path).getroot()
    suite = root if local_name(root.tag) == "testsuite" else root.find(".//testsuite")
    if suite is None:
        raise ValueError("no testsuite element")
    values = {key: int(suite.attrib.get(key, "0")) for key in
              ("tests", "failures", "errors", "skipped", "disabled")}
    if any(value < 0 for value in values.values()):
        raise ValueError("negative CTest counter")
    cases = root.findall(".//testcase")
    outcomes = {
        "failures": sum(case.find("failure") is not None for case in cases),
        "errors": sum(case.find("error") is not None for case in cases),
        "skipped": sum(case.find("skipped") is not None for case in cases),
    }
    if values["tests"] != len(cases):
        raise ValueError(
            f"CTest tests counter {values['tests']} does not match {len(cases)} testcases"
        )
    for key, observed in outcomes.items():
        if values[key] != observed:
            raise ValueError(
                f"CTest {key} counter {values[key]} does not match {observed} testcases"
            )
    if expected_tests is None:
        if values["tests"] <= 0:
            raise ValueError("zero tests")
    else:
        if values["tests"] != expected_tests:
            raise ValueError(
                f"expected {expected_tests} tests, got {values['tests']}"
            )
        if values["skipped"] or values["disabled"]:
            raise ValueError(
                f"native suite has {values['skipped']} skipped and "
                f"{values['disabled']} disabled tests"
            )
    if values["failures"] or values["errors"]:
        raise ValueError(f"failed tests: {values['failures']} failures, {values['errors']} errors")
    return values


def read_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def validate_latency(path: Path) -> dict:
    data = read_json(path)
    if data.get("schema") != 1 or data.get("units") != "ns":
        raise ValueError("unexpected latency schema/units")
    metrics = {item["label"]: item for item in data.get("metrics", [])}
    missing = set(BUDGETS_NS) - set(metrics)
    if missing:
        raise ValueError(f"missing latency metrics: {sorted(missing)}")
    for label, budget in BUDGETS_NS.items():
        metric = metrics[label]
        samples = metric.get("samples", [])
        count = int(metric.get("count", -1))
        if count <= 0 or len(samples) != count:
            raise ValueError(f"{label}: empty/mismatched samples")
        if any(not isinstance(value, int) or value < 0 for value in samples):
            raise ValueError(f"{label}: invalid raw sample")
        p50 = int(metric["p50"])
        p99 = int(metric["p99"])
        mean = float(metric["mean"])
        ordered = sorted(samples)
        expected_p50 = ordered[min(len(ordered) - 1, int(0.50 * len(ordered)))]
        expected_p99 = ordered[min(len(ordered) - 1, int(0.99 * len(ordered)))]
        expected_mean = sum(samples) / len(samples)
        if p50 != expected_p50 or p99 != expected_p99:
            raise ValueError(f"{label}: reported percentiles do not match raw samples")
        if not math.isfinite(mean) or not math.isclose(mean, expected_mean, rel_tol=5e-6, abs_tol=1e-6):
            raise ValueError(f"{label}: reported mean does not match raw samples")
        if p50 <= 0:
            raise ValueError(f"{label}: invalid timing statistic")
        if p50 > budget:
            raise ValueError(f"{label}: p50 {p50} exceeds {budget} ns")
        if label in REQUIRED_ENGINE_METRICS:
            total = int(metric["total"])
            if int(metric["productive"]) != total or total <= 0:
                raise ValueError(f"{label}: not all batches productive")
            if total != int(data.get("iterations", -1)):
                raise ValueError(f"{label}: productive total does not match benchmark iterations")
    return {label: {"count": metrics[label]["count"], "p50_ns": metrics[label]["p50"],
                    "p99_ns": metrics[label]["p99"]} for label in BUDGETS_NS}


def validate_coverage(directory: Path) -> dict:
    xml_path = directory / "coverage.xml"
    json_path = directory / "coverage.json"
    root = ET.parse(xml_path).getroot()
    valid = int(root.attrib.get("lines-valid", "0"))
    covered = int(root.attrib.get("lines-covered", "0"))
    rate = float(root.attrib.get("line-rate", "0"))
    if valid <= 0 or covered <= 0 or not (0 < rate <= 1):
        raise ValueError("coverage XML has no positive measured scope")
    data = read_json(json_path)
    if not data.get("files"):
        raise ValueError("coverage JSON has no files")
    json_valid = sum(len(entry["lines"]) for entry in data["files"])
    json_covered = sum(
        line["count"] > 0 for entry in data["files"] for line in entry["lines"]
    )
    if json_valid != valid or json_covered != covered:
        raise ValueError(
            f"coverage JSON/XML mismatch: json={json_covered}/{json_valid} "
            f"xml={covered}/{valid}"
        )
    if not math.isclose(rate, json_covered / json_valid, rel_tol=0.0, abs_tol=1e-12):
        raise ValueError("coverage JSON/XML line-rate mismatch")
    return {"lines_valid": valid, "lines_covered": covered, "line_rate": rate,
            "files": len(data["files"])}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", nargs="?", default="artifacts")
    parser.add_argument("--job-result", action="append", default=[],
                        help="name=success|failure|cancelled|skipped")
    args = parser.parse_args()
    root = Path(args.root)
    checks: list[dict] = []

    def check(hypothesis: str, name: str, function) -> None:
        try:
            detail = function()
            checks.append({"hypothesis": hypothesis, "name": name, "status": "PASS",
                           "detail": detail})
        except Exception as exc:  # evidence validation must fail closed
            checks.append({"hypothesis": hypothesis, "name": name, "status": "FAIL",
                           "detail": str(exc)})

    for value in args.job_result:
        name, _, result = value.partition("=")
        check("dependency", name, lambda result=result: _require_success(result))

    ctest_totals = 0
    for index, variant in enumerate(NATIVE_VARIANTS, start=1):
        def native_check(variant=variant):
            nonlocal ctest_totals
            result = parse_ctest(
                root / variant / "ctest.xml", expected_tests=EXPECTED_NATIVE_TESTS
            )
            ctest_totals += result["tests"]
            return result
        check(f"H{index}", f"native CTest {variant}", native_check)

    def oracle_check(log_name: str, marker: str) -> str:
        text = (root / "gcc-release-ON" / log_name).read_text(encoding="utf-8")
        if marker not in text:
            raise ValueError(f"success marker missing in {log_name}")
        return marker

    check("H4", "Python/C++ fee cross-validation",
          lambda: oracle_check("oracle-cross.log", "TODAS LAS VALIDACIONES CRUZADAS PASARON"))
    def comprehensive_check() -> str:
        text = (root / "gcc-release-ON" / "oracle-comprehensive.log").read_text(encoding="utf-8")
        if "Tests Pasados:  110/110" not in text or "Tests Fallidos: 0/110" not in text:
            raise ValueError("comprehensive oracle did not report 110/110 and 0/110")
        return "110/110 passed; 0/110 failed"
    check("H5", "comprehensive canary oracle", comprehensive_check)
    check("H6", "TWAP tau^1.5 scaling metric",
          lambda: oracle_check("oracle-twap.log", "Factor de varianza tau^1.5"))

    for variant in SANITIZER_VARIANTS:
        check("H8", f"sanitizer {variant}",
              lambda variant=variant: parse_ctest(
                  root / variant / "ctest.xml", expected_tests=EXPECTED_NATIVE_TESTS
              ))

    def latency_check():
        directory = root / "gcc-release-ON"
        result = validate_latency(directory / "latency.json")
        checker = (directory / "latency-check.log").read_text(encoding="utf-8")
        if "FAIL" in checker:
            raise ValueError("latency checker reported FAIL")
        return result
    check("H7", "latency samples and budgets", latency_check)

    def container_check():
        data = read_json(root / "container" / "smoke.json")
        expected = {"exit_code": 0, "user": "10001:10001", "network": "none",
                    "mode": "mock", "ticks": 1, "health_status": 200}
        for key, value in expected.items():
            if data.get(key) != value:
                raise ValueError(f"container {key}={data.get(key)!r}, expected {value!r}")
        return data
    check("H9", "container mock/non-root/offline/health", container_check)

    check("H10", "coverage build CTest", lambda: parse_ctest(
        root / "coverage" / "ctest.xml", expected_tests=EXPECTED_NATIVE_TESTS
    ))
    check("H10", "C++ coverage scope", lambda: validate_coverage(root / "coverage"))

    failed = [item for item in checks if item["status"] == "FAIL"]
    coverage = next((item["detail"] for item in checks
                     if item["name"] == "C++ coverage scope" and item["status"] == "PASS"), {})
    summary = {
        "schema": 1,
        "status": "PASS" if not failed else "FAIL",
        "native_ctest_total": ctest_totals,
        "checks": checks,
    }
    output = root / "validation"
    output.mkdir(parents=True, exist_ok=True)
    (output / "validation.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    lines = ["## CrowdIntel evidence validation", "",
             "| Metric | Baseline `main` | This run |",
             "|---|---|---|",
             f"| Native CTest per variant | 40/41 | {'41/41 in GCC, Clang, and offline variants' if all(c['status'] == 'PASS' for c in checks if c['hypothesis'] in {'H1', 'H2', 'H3'}) else 'FAIL or missing evidence'} |",
             f"| Engine latency productive batches | 0/10,000 (false green) | {'10,000/10,000 in each engine path' if any(c['hypothesis'] == 'H7' and c['status'] == 'PASS' for c in checks) else 'FAIL or missing evidence'} |",
             f"| H1–H10 gate | print-only assertions | {'parsed current-run artifacts; all checks passed' if not failed else 'FAIL: one or more checks failed'} |",
             f"| C++ line coverage (`core/`) | not configured | {coverage.get('line_rate', 0) * 100:.2f}% ({coverage.get('lines_covered', 0)}/{coverage.get('lines_valid', 0)}) |",
             "", "| Hypothesis | Check | Status | Detail |",
             "|---|---|---|---|"]
    for item in checks:
        detail = json.dumps(item["detail"], sort_keys=True).replace("|", "\\|")
        lines.append(f"| {item['hypothesis']} | {item['name']} | {item['status']} | `{detail}` |")
    lines.extend(["", f"Native CTest total: **{ctest_totals}**", ""])
    markdown = "\n".join(lines)
    (output / "validation.md").write_text(markdown + "\n", encoding="utf-8")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
            handle.write(markdown + "\n")
    print(markdown)
    return 1 if failed else 0


def _require_success(result: str) -> str:
    if result != "success":
        raise ValueError(f"dependency result is {result}")
    return result


if __name__ == "__main__":
    sys.exit(main())
