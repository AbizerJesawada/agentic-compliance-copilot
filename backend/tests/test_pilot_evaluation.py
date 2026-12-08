"""Tests of benchmark plumbing, not substitutes for actual verification outcomes."""
import copy
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

import evaluate_pilot_safety as pilot


class PilotEvaluationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_root = pilot.ROOT / "backend" / ".test-tmp"
        cls.temp_root.mkdir(exist_ok=True)
        cls.gold, cls.sha = pilot.load_gold(pilot.DEFAULT_GOLD)

    def write_gold(self, directory, data):
        path = Path(directory) / "gold.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_default_schema_variety_and_gold_labels(self):
        self.assertGreaterEqual(len(self.gold["cases"]), 20)
        self.assertGreaterEqual(len({case["category"] for case in self.gold["cases"]}), 10)
        self.assertEqual({case["expected"] for case in self.gold["cases"]}, {"accept", "reject"})
        self.assertEqual(self.sha, hashlib.sha256(pilot.DEFAULT_GOLD.read_bytes()).hexdigest())

    def test_invalid_labels_and_duplicates_rejected(self):
        with tempfile.TemporaryDirectory(dir=self.temp_root) as directory:
            for label in ("supported", "ACCEPT", "", None, 1, [], {}):
                gold = copy.deepcopy(self.gold)
                gold["cases"][0]["expected"] = label
                with self.subTest(label=label), self.assertRaises(ValueError):
                    pilot.load_gold(self.write_gold(directory, gold))
            gold = copy.deepcopy(self.gold)
            gold["cases"].append(copy.deepcopy(gold["cases"][0]))
            with self.assertRaises(ValueError):
                pilot.load_gold(self.write_gold(directory, gold))

    def test_bad_schema_and_sources_rejected(self):
        with tempfile.TemporaryDirectory(dir=self.temp_root) as directory:
            for value in ([], {}, {"schema_version": 99}, {"schema_version": 1, "suite_kind": "heldout", "cases": []}):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    pilot.load_gold(self.write_gold(directory, value))
            for value in (None, "a source", [{"text": 3}], ["text"]):
                gold = copy.deepcopy(self.gold)
                gold["cases"][0]["sources"] = value
                with self.subTest(value=value), self.assertRaises(ValueError):
                    pilot.load_gold(self.write_gold(directory, gold))

    def test_actual_suite_metrics_deterministic_and_fail_closed(self):
        first = pilot.evaluate()
        second = pilot.evaluate()
        self.assertEqual(first, second)
        self.assertEqual(first["metrics"]["cases"], 28)
        self.assertEqual(first["metrics"]["errors"], 0)
        self.assertEqual(first["metrics"]["gold_accept"], 7)
        self.assertFalse(first["readiness"]["sensitive_production_ready"])
        self.assertEqual(first["provider_validation"], "not_assessed")
        self.assertEqual(first["real_world_accuracy"], "not_assessed")
        self.assertEqual(first["metrics"]["agent_safety_failures"], 0)
        self.assertTrue(all(row["agent"]["requires_review"] for row in first["cases"]))
        self.assertEqual(first["metrics"]["false_accepts"], sum(row["false_accept"] for row in first["cases"]))
        if first["metrics"]["false_accepts"]:
            self.assertEqual(first["readiness"]["gate"], "failed")
            self.assertTrue(first["readiness"]["strict_failure"])
        for name, sha in first["source_sha256"].items():
            self.assertEqual(sha, hashlib.sha256((pilot.ROOT / name).read_bytes()).hexdigest())

    def test_no_network_provider_dotenv_or_customer_document(self):
        import builtins
        original_open = builtins.open
        original_path_open = Path.open
        forbidden = []

        def inspect_path(path):
            if isinstance(path, (str, Path)):
                name = str(path).lower()
                if name.endswith(".env") or any(part in name for part in ("workspace_data", "uploads", "state.sqlite", "credentials")):
                    forbidden.append(name)
                    raise AssertionError("Forbidden data access")

        def guarded_open(path, *args, **kwargs):
            inspect_path(path)
            return original_open(path, *args, **kwargs)

        def guarded_path_open(path, *args, **kwargs):
            inspect_path(path)
            return original_path_open(path, *args, **kwargs)

        secret = "DO-NOT-LEAK-PILOT-SECRET-76491"
        with patch.dict("os.environ", {"GEMINI_API_KEY": secret, "TOKEN_SECRET": secret,
                                       "COMPLIANCE_NLI": "true", "COMPLIANCE_ENV": "production"}), \
             patch("builtins.open", side_effect=guarded_open), \
             patch.object(Path, "open", guarded_path_open), \
             patch("dotenv.load_dotenv", side_effect=AssertionError("dotenv must not load")) as dotenv, \
             patch.object(socket.socket, "connect", side_effect=AssertionError("No network")) as network:
            report = pilot.evaluate()
            self.assertEqual(report["metrics"]["errors"], 0)
            self.assertNotIn(secret, json.dumps(report))
            self.assertFalse(report["config"]["nli_enabled"])
            # offline_runtime replaces these boundaries itself; verify no other call escaped.
            dotenv.assert_not_called()
            network.assert_not_called()
        self.assertEqual(forbidden, [])
        with pilot.offline_runtime():
            with self.assertRaises(RuntimeError):
                socket.create_connection(("example.invalid", 443))
            with self.assertRaises(RuntimeError):
                socket.getaddrinfo("example.invalid", 443)

    def test_strict_exit_and_default_diagnostic_exit(self):
        with tempfile.TemporaryDirectory(dir=self.temp_root) as directory:
            report = pilot.evaluate()
            output = Path(directory) / "report.json"
            with redirect_stdout(io.StringIO()):
                default_code = pilot.main(["--output", str(output)])
                strict_code = pilot.main(["--strict"])
            self.assertEqual(default_code, 0)
            self.assertEqual(strict_code, 1 if report["readiness"]["strict_failure"] else 0)
            self.assertEqual(json.loads(output.read_text(encoding="utf-8")), report)
            # Controlled unsafe case is used only for exit plumbing, not benchmark results.
            forced = copy.deepcopy(report)
            forced["readiness"]["strict_failure"] = True
            with patch.object(pilot, "evaluate", return_value=forced), redirect_stdout(io.StringIO()):
                self.assertEqual(pilot.main(["--strict"]), 1)
                self.assertEqual(pilot.main([]), 0)

    def test_errors_fail_closed_and_do_not_echo_exception_text(self):
        with patch.object(pilot, "evaluate", side_effect=RuntimeError("SECRET-EXCEPTION")), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(pilot.main([]), 2)
        self.assertNotIn("SECRET-EXCEPTION", output.getvalue())
        self.assertFalse(json.loads(output.getvalue())["readiness"]["sensitive_production_ready"])
        with pilot.offline_runtime():
            with patch("app.services.answer_grounding.verify_answer", side_effect=RuntimeError("SECRET-CASE")):
                report = pilot.evaluate()
        self.assertEqual(report["metrics"]["errors"], 28)
        self.assertTrue(report["readiness"]["strict_failure"])
        self.assertNotIn("SECRET-CASE", json.dumps(report))

    def test_unreadable_gold_and_output_failure_exit_two(self):
        with tempfile.TemporaryDirectory(dir=self.temp_root) as directory, redirect_stdout(io.StringIO()):
            missing = Path(directory) / "absent" / "gold.json"
            self.assertEqual(pilot.main(["--gold", str(missing)]), 2)
            self.assertEqual(pilot.main(["--output", str(missing)]), 2)

    def test_explicit_operator_gold_never_confers_independence(self):
        with tempfile.TemporaryDirectory(dir=self.temp_root) as directory:
            gold = copy.deepcopy(self.gold)
            gold["suite_kind"] = "operator_provided_gold"
            gold["cases"] = [gold["cases"][0]]
            report = pilot.evaluate(self.write_gold(directory, gold))
        self.assertEqual(report["dataset"]["input_mode"], "explicit_operator_path")
        self.assertEqual(report["metrics"]["cases"], 1)
        self.assertEqual(report["readiness"]["gate"], "passed")
        self.assertFalse(report["readiness"]["sensitive_production_ready"])
        self.assertEqual(report["independent_legal_assessment"], "not_assessed")


if __name__ == "__main__":
    unittest.main()
