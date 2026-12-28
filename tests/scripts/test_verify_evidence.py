#!/usr/bin/env python3
"""Regression tests for CrowdIntel evidence and verification guards."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

REPO_ROOT = Path(__file__).resolve().parents[2]
VALIDATOR_PATH = REPO_ROOT / "scripts" / "validate_evidence.py"
VERIFY_PATH = REPO_ROOT / "scripts" / "verify.sh"
PINNED_SECP_COMMIT = "6e2c8bc4ecdc6e71dbe7a368f360d8d453ce435d"

spec = importlib.util.spec_from_file_location("validate_evidence", VALIDATOR_PATH)
if spec is None or spec.loader is None:
    raise RuntimeError(f"cannot load {VALIDATOR_PATH}")
validate_evidence = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validate_evidence)


class ParseCtestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.path = Path(self.tempdir.name) / "ctest.xml"

    def write_suite(self, **overrides: int) -> None:
        values = {
            "tests": "41",
            "failures": "0",
            "errors": "0",
            "skipped": "0",
            "disabled": "0",
        }
        values.update({key: str(value) for key, value in overrides.items()})
        root = ET.Element("testsuite", values)
        for index in range(int(values["tests"])):
            case = ET.SubElement(root, "testcase", name=f"case-{index}")
            if index < int(values["failures"]):
                ET.SubElement(case, "failure")
            elif index < int(values["failures"]) + int(values["errors"]):
                ET.SubElement(case, "error")
            elif index < int(values["failures"]) + int(values["errors"]) + int(values["skipped"]):
                ET.SubElement(case, "skipped")
        ET.ElementTree(root).write(
            self.path, encoding="utf-8", xml_declaration=True
        )

    def test_accepts_exact_complete_native_suite(self) -> None:
        self.write_suite()
        self.assertEqual(
            validate_evidence.parse_ctest(self.path, expected_tests=41)["tests"], 41
        )

    def test_rejects_wrong_native_test_count(self) -> None:
        for count in (0, 1, 40, 42):
            with self.subTest(count=count):
                self.write_suite(tests=count)
                with self.assertRaises(ValueError):
                    validate_evidence.parse_ctest(self.path, expected_tests=41)

    def test_rejects_skipped_or_disabled_native_tests(self) -> None:
        for key in ("skipped", "disabled"):
            with self.subTest(key=key):
                self.write_suite(**{key: 1})
                with self.assertRaises(ValueError):
                    validate_evidence.parse_ctest(self.path, expected_tests=41)

    def test_rejects_suite_counter_testcase_mismatch(self) -> None:
        self.write_suite()
        root = ET.parse(self.path).getroot()
        root.set("tests", "42")
        ET.ElementTree(root).write(self.path, encoding="utf-8", xml_declaration=True)
        with self.assertRaisesRegex(ValueError, "does not match 41 testcases"):
            validate_evidence.parse_ctest(self.path, expected_tests=41)

    def test_rejects_failures_or_errors(self) -> None:
        for key in ("failures", "errors"):
            with self.subTest(key=key):
                self.write_suite(**{key: 1})
                with self.assertRaises(ValueError):
                    validate_evidence.parse_ctest(self.path, expected_tests=41)


class LatencyEvidenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.path = Path(self.tempdir.name) / "latency.json"

    def write_latency(self) -> None:
        metrics = []
        for label in validate_evidence.BUDGETS_NS:
            samples = [100, 200, 300, 400]
            ordered = sorted(samples)
            metrics.append({
                "label": label,
                "count": len(samples),
                "productive": len(samples),
                "total": len(samples),
                "samples": samples,
                "p50": ordered[int(0.50 * len(ordered))],
                "p99": ordered[int(0.99 * len(ordered))],
                "mean": sum(samples) / len(samples),
            })
        self.path.write_text(json.dumps({
            "schema": 1,
            "units": "ns",
            "iterations": 4,
            "metrics": metrics,
        }), encoding="utf-8")

    def test_accepts_statistics_reconciled_with_raw_samples(self) -> None:
        self.write_latency()
        result = validate_evidence.validate_latency(self.path)
        self.assertEqual(result["decision+pool+mock-submit"]["count"], 4)

    def test_rejects_percentile_not_derived_from_samples(self) -> None:
        self.write_latency()
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["metrics"][0]["p50"] = 999
        self.path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "percentiles do not match"):
            validate_evidence.validate_latency(self.path)


class CoverageEvidenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)

    def write_coverage(self, json_covered: int = 1) -> None:
        (self.root / "coverage.xml").write_text(
            '<coverage line-rate="0.5" lines-covered="1" lines-valid="2"/>',
            encoding="utf-8",
        )
        (self.root / "coverage.json").write_text(json.dumps({
            "files": [{"lines": [
                {"line_number": 1, "count": 1},
                {"line_number": 2, "count": json_covered - 1},
            ]}],
        }), encoding="utf-8")

    def test_accepts_matching_json_and_xml(self) -> None:
        self.write_coverage()
        result = validate_evidence.validate_coverage(self.root)
        self.assertEqual(result["lines_covered"], 1)

    def test_rejects_json_xml_count_mismatch(self) -> None:
        self.write_coverage(json_covered=2)
        with self.assertRaisesRegex(ValueError, "JSON/XML mismatch"):
            validate_evidence.validate_coverage(self.root)


class VerifyScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.work = self.root / "work"
        self.artifacts = self.root / "artifacts"
        self.build = self.root / "build"
        self.secp = self.root / "secp256k1"
        self.bin = self.root / "bin"
        self.git_log = self.root / "git.log"
        self.cmake_log = self.root / "cmake.log"
        self.bin.mkdir()
        (self.secp / "build" / "lib").mkdir(parents=True)
        (self.secp / ".git").mkdir()
        (self.secp / "build" / "lib" / "libsecp256k1.a").write_bytes(b"")
        (self.secp / "include").mkdir()
        (self.secp / "include" / "secp256k1.h").write_text("", encoding="utf-8")
        self.write_executable(
            self.bin / "git",
            """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$GIT_CALL_LOG"
if [[ "$1" == "-C" && "$2" == "$SECP256K1_ROOT" ]]; then
  if [[ "${FAKE_SECP_IS_GIT:-1}" == 0 ]]; then exit 1; fi
  if [[ "$3" == "rev-parse" && "$4" == "HEAD" ]]; then
    printf '%s\\n' "$FAKE_SECP_HEAD"
    exit 0
  fi
  if [[ "$3" == "rev-parse" && "$4" == "--git-dir" ]]; then
    printf '%s\\n' .git
    exit 0
  fi
  if [[ "$3" == "checkout" ]]; then exit 1; fi
fi
if [[ "$*" == *"rev-parse HEAD"* ]]; then printf '%s\\n' dummy-repo-head; fi
if [[ "$*" == *"branch --show-current"* ]]; then printf '%s\\n' test-branch; fi
exit 0
""",
        )
        self.write_executable(
            self.bin / "cmake",
            """#!/usr/bin/env bash
if [[ "$1" == "--version" ]]; then
  printf '%s\\n' 'cmake version test-stub'
  exit 0
fi
printf '%s\\n' "$*" >> "$CMAKE_CALL_LOG"
exit 97
""",
        )

    @staticmethod
    def write_executable(path: Path, content: str) -> None:
        path.write_text(content, encoding="utf-8")
        path.chmod(0o755)

    def run_verify(self, build_dir: Path, **extra_env: str) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.update(
            {
                "CROWDINTEL_WORK_ROOT": str(self.work),
                "CROWDINTEL_ARTIFACT_DIR": str(self.artifacts),
                "CROWDINTEL_BUILD_DIR": str(build_dir),
                "CROWDINTEL_NETWORK": "OFF",
                "SECP256K1_ROOT": str(self.secp),
                "FAKE_SECP_HEAD": PINNED_SECP_COMMIT,
                "GIT_CALL_LOG": str(self.git_log),
                "CMAKE_CALL_LOG": str(self.cmake_log),
                "PYTHON": sys.executable,
                "PATH": f"{self.bin}{os.pathsep}{env['PATH']}",
            }
        )
        env.update(extra_env)
        return subprocess.run(
            ["bash", str(VERIFY_PATH)],
            cwd=REPO_ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=15,
            check=False,
        )

    def test_rejects_repo_root_as_build_dir(self) -> None:
        result = self.run_verify(REPO_ROOT)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("build directory must be outside the repository", result.stderr)

    def test_rejects_repo_descendant_as_build_dir(self) -> None:
        result = self.run_verify(REPO_ROOT / "build-should-be-rejected")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("build directory must be outside the repository", result.stderr)

    def test_rebuilds_existing_secp_build_with_wrong_revision(self) -> None:
        result = self.run_verify(self.build, FAKE_SECP_HEAD="0" * 40)
        self.assertEqual(result.returncode, 1, result.stderr)
        calls = self.git_log.read_text(encoding="utf-8")
        self.assertIn(f"-C {self.secp} rev-parse HEAD", calls)
        self.assertIn(f"-C {self.secp} checkout --detach {PINNED_SECP_COMMIT}", calls)

    def test_reuses_existing_secp_build_only_at_pinned_revision(self) -> None:
        result = self.run_verify(self.build)
        self.assertEqual(result.returncode, 97, result.stderr)
        calls = self.git_log.read_text(encoding="utf-8")
        self.assertIn(f"-C {self.secp} rev-parse HEAD", calls)
        self.assertNotIn("checkout --detach", calls)

    def test_rejects_unverifiable_secp_build(self) -> None:
        (self.secp / ".git").rmdir()
        result = self.run_verify(self.build, FAKE_SECP_IS_GIT="0")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cannot validate", result.stderr)


if __name__ == "__main__":
    unittest.main()
