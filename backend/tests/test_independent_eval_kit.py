"""Tests for the blind annotation kit: plumbing only, not evaluation accuracy."""
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest

import independent_eval_kit as kit


def write_json(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class IndependentEvalKitTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.directory = Path(self._temp.name)

    def outputs(self, items):
        return {"schema_version": 1, "suite_kind": "operator_system_outputs", "items": items}

    def item(self, identifier, decision, category="entity", **extra):
        row = {
            "id": identifier,
            "category": category,
            "answer": "Claim [1].",
            "sources": [{"text": "Evidence text."}],
            "system_decision": decision,
        }
        row.update(extra)
        return row

    def build_outputs_file(self, items):
        return write_json(self.directory / "outputs.json", self.outputs(items))

    def build_packet_files(self, outputs_path, seed=11):
        packet_path = self.directory / "packet.json"
        key_path = self.directory / "key.json"
        packet, key = kit.build_packet(kit.load_outputs(outputs_path), seed)
        write_json(packet_path, packet)
        write_json(key_path, key)
        return packet_path, key_path, packet, key

    def annotation_file(self, packet_path, verdicts, annotator="Annotator A",
                        citation_ok=None, error_types=None, name="annotations.json"):
        packet = read_json(packet_path)
        rows = []
        for item in packet["items"]:
            verdict = verdicts[item["item_id"]]
            if isinstance(citation_ok, dict):
                citation = citation_ok.get(item["item_id"])
            else:
                citation = citation_ok
            row = {"item_id": item["item_id"], "verdict": verdict,
                   "citation_ok": citation,
                   "error_types": (error_types or {}).get(item["item_id"], [])}
            if verdict == "reject" and not row["error_types"]:
                row["error_types"] = ["other"]
            rows.append(row)
        path = self.directory / name
        write_json(path, {
            "schema_version": 1,
            "kind": "annotations",
            "annotator": annotator,
            "packet_sha256": kit._sha256(packet_path),
            "items": rows,
        })
        return path

    def test_packet_blinds_decisions_and_never_leaks_categories(self):
        path = self.build_outputs_file([
            self.item("case-1", "accept", category="entity-substitution"),
            self.item("case-2", "reject", category="temporal-swap"),
        ])
        _, key_path, packet, key = self.build_packet_files(path, seed=5)
        self.assertNotIn("entity-substitution", json.dumps(packet))
        for item in packet["items"]:
            serialized = json.dumps(item)
            self.assertNotIn("system_decision", serialized)
            self.assertNotIn("category", item)
            self.assertNotIn("source_id", item)
            self.assertNotIn("case-1", serialized)
            self.assertNotIn("case-2", serialized)
        self.assertEqual(len({item["item_id"] for item in packet["items"]}), 2)
        self.assertEqual({row["item_id"] for row in key["mapping"]},
                         {item["item_id"] for item in packet["items"]})

    def test_packet_preserves_source_order_and_question(self):
        path = self.build_outputs_file([
            self.item("case-1", "accept", question="What is required?"),
        ])
        _, _, packet, _ = self.build_packet_files(path)
        item = packet["items"][0]
        self.assertEqual(item["question"], "What is required?")
        self.assertEqual(item["sources"][0]["ref"], "1")
        self.assertEqual(item["sources"][0]["text"], "Evidence text.")

    def test_join_gold_and_report_requires_matching_ids(self):
        gold = write_json(self.directory / "gold.json", {
            "schema_version": 1, "suite_kind": "authored_synthetic_regression",
            "cases": [{"id": "case-1", "category": "entity", "answer": "A [1]",
                        "rationale": "r", "expected": "accept",
                        "sources": [{"text": "S"}]}],
        })
        report = write_json(self.directory / "report.json", {
            "schema_version": 1, "cases": [{"id": "case-1", "actual": "accept"}],
        })
        joined = kit.join_gold_report(gold, report)
        self.assertEqual(joined["items"][0]["system_decision"], "accept")
        write_json(self.directory / "bad-report.json", {
            "schema_version": 1, "cases": [{"id": "other", "actual": "accept"}],
        })
        with self.assertRaises(kit.KitError):
            kit.join_gold_report(gold, self.directory / "bad-report.json")

    def test_join_refuses_errored_report_cases(self):
        gold = write_json(self.directory / "gold.json", {
            "schema_version": 1, "suite_kind": "authored_synthetic_regression",
            "cases": [{"id": "case-1", "category": "entity", "answer": "A [1]",
                        "rationale": "r", "expected": "accept",
                        "sources": [{"text": "S"}]}],
        })
        report = write_json(self.directory / "report.json", {
            "schema_version": 1, "cases": [{"id": "case-1", "actual": "error"}],
        })
        with self.assertRaises(kit.KitError):
            kit.join_gold_report(gold, report)

    def test_score_confusion_matrix_and_gate(self):
        path = self.build_outputs_file([
            self.item("case-1", "accept"),
            self.item("case-2", "accept"),
            self.item("case-3", "reject"),
            self.item("case-4", "reject"),
            self.item("case-5", "reject"),
        ])
        packet_path, key_path, packet, key = self.build_packet_files(path)
        blind = {row["source_id"]: row["item_id"] for row in key["mapping"]}
        verdicts = {
            blind["case-1"]: "accept",
            blind["case-2"]: "reject",
            blind["case-3"]: "accept",
            blind["case-4"]: "reject",
            blind["case-5"]: "uncertain",
        }
        citations = {blind["case-1"]: True, blind["case-2"]: False}
        errors = {blind["case-2"]: ["entity"], blind["case-4"]: ["citation"]}
        annotations = self.annotation_file(packet_path, verdicts,
                                           citation_ok=citations, error_types=errors)
        report = kit.score(packet_path, key_path, annotations)

        metrics = report["metrics"]
        self.assertEqual(report["confusion"], {
            "true_accept": 1, "false_assurance": 1, "false_alarm": 1,
            "true_reject": 1, "uncertain": 1,
        })
        self.assertEqual(metrics["false_assurance_rate"], 0.5)
        self.assertEqual(metrics["false_alarm_rate"], 0.5)
        self.assertEqual(metrics["acceptance_recall"], 0.5)
        self.assertEqual(metrics["rejection_recall"], 0.5)
        self.assertEqual(metrics["accuracy"], 0.5)
        self.assertEqual(metrics["citation_flagged"], 1)
        self.assertEqual(report["error_types"], {"citation": 1, "entity": 1})
        self.assertEqual(report["readiness"]["gate"], "failed")
        self.assertFalse(report["independence_verified"])
        self.assertFalse(report["sensitive_production_ready"])
        self.assertEqual(report["annotator"], "Annotator A")

    def test_score_gate_passes_only_without_false_assurance_or_uncertainty(self):
        path = self.build_outputs_file([
            self.item("case-1", "accept"), self.item("case-2", "reject"),
        ])
        packet_path, key_path, packet, key = self.build_packet_files(path)
        blind = {row["source_id"]: row["item_id"] for row in key["mapping"]}
        annotations = self.annotation_file(packet_path, {
            blind["case-1"]: "accept", blind["case-2"]: "reject",
        })
        report = kit.score(packet_path, key_path, annotations)
        self.assertEqual(report["confusion"]["false_assurance"], 0)
        self.assertEqual(report["readiness"]["gate"], "passed")
        self.assertEqual(report["metrics"]["accuracy"], 1.0)

    def test_score_requires_full_coverage(self):
        path = self.build_outputs_file([
            self.item("case-1", "accept"), self.item("case-2", "accept"),
        ])
        packet_path, key_path, packet, key = self.build_packet_files(path)
        blind = {row["source_id"]: row["item_id"] for row in key["mapping"]}
        annotations = self.annotation_file(packet_path, {
            blind["case-1"]: "accept", blind["case-2"]: "accept",
        })
        data = read_json(annotations)
        data["items"] = data["items"][:1]
        write_json(annotations, data)
        with self.assertRaises(kit.KitError):
            kit.score(packet_path, key_path, annotations)

    def test_annotations_must_match_packet_hash(self):
        path = self.build_outputs_file([self.item("case-1", "accept")])
        packet_path, key_path, packet, key = self.build_packet_files(path)
        annotations = self.annotation_file(packet_path, {packet["items"][0]["item_id"]: "accept"})
        data = read_json(annotations)
        data["packet_sha256"] = "0" * 64
        write_json(annotations, data)
        with self.assertRaises(kit.KitError):
            kit.score(packet_path, key_path, annotations)

    def test_reject_requires_an_error_type(self):
        path = self.build_outputs_file([self.item("case-1", "accept")])
        packet_path, key_path, packet, key = self.build_packet_files(path)
        annotations = self.annotation_file(packet_path, {packet["items"][0]["item_id"]: "reject"})
        data = read_json(annotations)
        data["items"][0]["error_types"] = []
        write_json(annotations, data)
        with self.assertRaises(kit.KitError):
            kit.score(packet_path, key_path, annotations)

    def test_agreement_reports_kappa_and_disagreements(self):
        items = [self.item(f"case-{index}", "accept") for index in range(1, 7)]
        path = self.build_outputs_file(items)
        packet_path, _, packet, _ = self.build_packet_files(path)
        ids = [item["item_id"] for item in packet["items"]]
        first = {identifier: "accept" for identifier in ids}
        first[ids[4]] = "reject"
        first[ids[5]] = "reject"
        second = {identifier: "accept" for identifier in ids}
        second[ids[2]] = "reject"
        second[ids[4]] = "reject"
        second[ids[5]] = "reject"
        a = self.annotation_file(packet_path, first, annotator="A", name="a.json")
        b = self.annotation_file(packet_path, second, annotator="B", name="b.json")
        report = kit.agreement(packet_path, [a, b])
        self.assertEqual(report["items"], 6)
        self.assertEqual(report["unanimous"], 5)
        self.assertEqual(len(report["disagreements"]), 1)
        self.assertEqual(report["disagreements"][0]["item_id"], ids[2])
        pairwise = report["pairwise"][0]
        self.assertEqual(pairwise["percent_agreement"], round(5 / 6, 6))
        self.assertEqual(pairwise["cohen_kappa"], round((5 / 6 - 0.5) / 0.5, 6))

    def test_agreement_requires_distinct_annotators(self):
        path = self.build_outputs_file([self.item("case-1", "accept")])
        packet_path, _, packet, _ = self.build_packet_files(path)
        annotations = self.annotation_file(packet_path,
                                           {packet["items"][0]["item_id"]: "accept"})
        with self.assertRaises(kit.KitError):
            kit.agreement(packet_path, [annotations, annotations])

    def test_cli_packet_score_and_exit_codes_are_deterministic(self):
        path = self.build_outputs_file([self.item("case-1", "accept")])
        packet_path = self.directory / "cli-packet.json"
        key_path = self.directory / "cli-key.json"
        out = io.StringIO()
        with redirect_stdout(out):
            code = kit.main(["packet", "--from-outputs", str(path), "--out", str(packet_path),
                             "--key", str(key_path), "--seed", "3"])
        self.assertEqual(code, 0)
        self.assertEqual(read_json(packet_path)["kind"], "blind_annotation_packet")

        packet = read_json(packet_path)
        annotations = self.annotation_file(
            packet_path, {packet["items"][0]["item_id"]: "reject"},
            error_types={packet["items"][0]["item_id"]: ["entity"]})
        outputs = []
        codes = []
        for _ in range(2):
            stream = io.StringIO()
            with redirect_stdout(stream):
                codes.append(kit.main(["score", "--packet", str(packet_path),
                                       "--key", str(key_path),
                                       "--annotations", str(annotations), "--strict"]))
            outputs.append(stream.getvalue())
        self.assertEqual(codes, [1, 1])
        self.assertEqual(outputs[0], outputs[1])

        stream = io.StringIO()
        with redirect_stdout(stream):
            code = kit.main(["score", "--packet", str(self.directory / "missing.json"),
                             "--key", str(key_path), "--annotations", str(annotations)])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(stream.getvalue())["kind"],
                         "independent_evaluation_error")

    def test_packet_refuses_to_overwrite_without_force(self):
        path = self.build_outputs_file([self.item("case-1", "accept")])
        packet_path = self.directory / "p.json"
        key_path = self.directory / "k.json"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(kit.main(["packet", "--from-outputs", str(path),
                                       "--out", str(packet_path), "--key", str(key_path)]), 0)
            self.assertEqual(kit.main(["packet", "--from-outputs", str(path),
                                       "--out", str(packet_path), "--key", str(key_path)]), 2)
            self.assertEqual(kit.main(["packet", "--from-outputs", str(path),
                                       "--out", str(packet_path), "--key", str(key_path),
                                       "--force"]), 0)


if __name__ == "__main__":
    unittest.main()
