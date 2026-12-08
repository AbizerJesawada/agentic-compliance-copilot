"""Blind annotation toolkit for operator-run independent evaluation.

This tool does **not** create independent labels and cannot verify independence.
It only (a) turns system outputs into a blinded annotation packet, (b) reports
inter-annotator agreement, and (c) scores a final annotation file against the
system's decisions. A low false-assurance count produced here is still bounded
by the documents chosen, the annotators' independence, and the sample size.

Standard library only. No network, provider, model or document store is used.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import secrets
import sys
from collections import Counter
from pathlib import Path

SCHEMA_VERSION = 1
VERDICTS = ("accept", "reject", "uncertain")
SYSTEM_DECISIONS = ("accept", "reject")
ERROR_TYPES = (
    "entity",
    "scope",
    "temporal",
    "role",
    "number",
    "quantifier",
    "negation",
    "omission",
    "citation",
    "other",
)
KIND_PACKET = "blind_annotation_packet"
KIND_KEY = "annotation_key"
KIND_ANNOTATIONS = "annotations"
KIND_SCORE = "independent_evaluation_score"
KIND_AGREEMENT = "annotation_agreement"
KIND_ERROR = "independent_evaluation_error"

ANNOTATION_GUIDE = {
    "unit": "Judge one answer against only the sources and optional context shown.",
    "accept": "Every material claim in the answer is supported by the cited source, "
    "and no material exception, condition, entity, scope or time boundary is dropped.",
    "reject": "At least one material claim is unsupported or contradicted, or the "
    "answer should have abstained. Record at least one error type.",
    "uncertain": "The evidence shown is insufficient to decide. Unresolved items "
    "fail the safety gate; adjudicate them before scoring.",
    "citation_ok": "true when every citation points to evidence that supports the "
    "sentence it is attached to; false when any is wrong or missing; null if not judged.",
    "error_types": list(ERROR_TYPES),
    "blinding": "System decisions and gold labels are intentionally absent. Do not "
    "infer them from item order. Work independently before discussing disagreements.",
}


class KitError(ValueError):
    """A deterministic, operator-facing validation failure."""


def _require(condition, message):
    if not condition:
        raise KitError(message)


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _read_object(path, label):
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except OSError:
        raise KitError(f"{label} is not readable") from None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise KitError(f"{label} is not valid JSON") from None
    _require(isinstance(data, dict), f"{label} must be a JSON object")
    return data


def _write_json(path, payload):
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    Path(path).write_text(text, encoding="utf-8", newline="\n")


def _emit(payload):
    print(json.dumps(payload, indent=2, sort_keys=True), flush=True)


def _text_list(sources, label):
    _require(isinstance(sources, list), f"{label} must be a list")
    rows = []
    for source in sources:
        _require(isinstance(source, dict), f"{label} entries must be objects")
        _require(isinstance(source.get("text"), str) and source["text"].strip(),
                 f"{label} entries require nonempty text")
        rows.append({"text": source["text"]})
        if isinstance(source.get("ref"), (str, int)):
            rows[-1]["ref"] = str(source["ref"])
    return rows


def load_outputs(path):
    """Load generic system outputs produced by any Q&A run."""
    data = _read_object(path, "system outputs")
    _require(data.get("schema_version") == SCHEMA_VERSION,
             "system outputs schema_version must be 1")
    items = data.get("items")
    _require(isinstance(items, list) and items, "system outputs items must be a nonempty list")
    seen = set()
    for item in items:
        _require(isinstance(item, dict), "each system output item must be an object")
        identifier = item.get("id")
        _require(isinstance(identifier, str) and identifier.strip(),
                 "each system output item requires a nonempty string id")
        _require(identifier not in seen, "system output ids must be unique")
        seen.add(identifier)
        _require(isinstance(item.get("answer"), str) and item["answer"].strip(),
                 "each system output item requires a nonempty answer")
        if item.get("category") is not None:
            _require(isinstance(item["category"], str) and item["category"].strip(),
                     "system output category must be a nonempty string")
        item["sources"] = _text_list(item.get("sources", []), "system output sources")
        if item.get("context") is not None:
            item["context"] = _text_list(item["context"], "system output context")
        _require(item.get("system_decision") in SYSTEM_DECISIONS,
                 "system_decision must be accept or reject")
    return data


def load_gold(path):
    """Validate the authored/operator gold schema used by evaluate_pilot_safety."""
    data = _read_object(path, "gold file")
    _require(data.get("schema_version") == SCHEMA_VERSION, "gold schema_version must be 1")
    cases = data.get("cases")
    _require(isinstance(cases, list) and cases, "gold cases must be a nonempty list")
    seen = set()
    for case in cases:
        _require(isinstance(case, dict), "each gold case must be an object")
        _require(isinstance(case.get("id"), str) and case["id"].strip(),
                 "each gold case requires a nonempty string id")
        _require(case["id"] not in seen, "gold case ids must be unique")
        seen.add(case["id"])
        _require(isinstance(case.get("answer"), str) and case["answer"].strip(),
                 "each gold case requires a nonempty answer")
        _require(case.get("expected") in ("accept", "reject"),
                 "gold expected must be accept or reject")
        _require(isinstance(case.get("category"), str) and case["category"].strip(),
                 "each gold case requires a nonempty category")
        case["sources"] = _text_list(case.get("sources"), "gold sources")
    return data


def load_report(path):
    data = _read_object(path, "evaluation report")
    cases = data.get("cases")
    _require(isinstance(cases, list) and cases, "evaluation report cases must be a nonempty list")
    decisions = {}
    for case in cases:
        _require(isinstance(case, dict), "each report case must be an object")
        identifier = case.get("id")
        _require(isinstance(identifier, str) and identifier,
                 "each report case requires an id")
        _require(identifier not in decisions, "report case ids must be unique")
        actual = case.get("actual")
        _require(actual in SYSTEM_DECISIONS,
                 "report actual must be accept or reject; errored cases cannot be scored")
        decisions[identifier] = actual
    return decisions


def join_gold_report(gold_path, report_path):
    """Convert a gold file plus an evaluate_pilot_safety report into system outputs.

    This is a convenience join for dry runs. It does not make the result
    independent: the gold and the system share the same authored suite.
    """
    gold = load_gold(gold_path)
    decisions = load_report(report_path)
    gold_ids = {case["id"] for case in gold["cases"]}
    _require(gold_ids == set(decisions), "report cases must match gold ids exactly")
    items = []
    for case in gold["cases"]:
        items.append({
            "id": case["id"],
            "category": case["category"],
            "answer": case["answer"],
            "sources": [{"text": source["text"]} for source in case["sources"]],
            "system_decision": decisions[case["id"]],
        })
    return {"schema_version": SCHEMA_VERSION, "suite_kind": "joined_gold_and_report",
            "items": items}


def build_packet(outputs, seed):
    items = outputs["items"]
    rng = random.Random(seed)
    order = list(range(len(items)))
    rng.shuffle(order)
    width = max(3, len(str(len(items))))
    packet_items = []
    mapping = []
    for position, index in enumerate(order, 1):
        item = items[index]
        blind_id = f"item-{position:0{width}d}"
        packet_item = {
            "item_id": blind_id,
            "answer": item["answer"],
            "sources": [
                {"ref": str(source.get("ref", source_position)), "text": source["text"]}
                for source_position, source in enumerate(item["sources"], 1)
            ],
        }
        if isinstance(item.get("question"), str) and item["question"].strip():
            packet_item["question"] = item["question"]
        if item.get("context"):
            packet_item["context"] = [
                {"ref": f"C{position}", "text": source["text"]}
                for position, source in enumerate(item["context"], 1)
            ]
        packet_items.append(packet_item)
        mapping.append({
            "item_id": blind_id,
            "source_id": item["id"],
            "category": item.get("category") or "uncategorised",
            "system_decision": item["system_decision"],
        })
    packet = {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND_PACKET,
        "instructions": ANNOTATION_GUIDE,
        "items": packet_items,
    }
    key = {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND_KEY,
        "blinding_seed": str(seed),
        "mapping": mapping,
    }
    return packet, key


def load_packet(path):
    data = _read_object(path, "packet")
    _require(data.get("schema_version") == SCHEMA_VERSION, "packet schema_version must be 1")
    _require(data.get("kind") == KIND_PACKET, "file is not a blind annotation packet")
    items = data.get("items")
    _require(isinstance(items, list) and items, "packet items must be a nonempty list")
    seen = set()
    for item in items:
        _require(isinstance(item, dict), "each packet item must be an object")
        identifier = item.get("item_id")
        _require(isinstance(identifier, str) and identifier,
                 "each packet item requires an item_id")
        _require(identifier not in seen, "packet item ids must be unique")
        seen.add(identifier)
        _require(isinstance(item.get("answer"), str), "each packet item requires an answer")
        _require(isinstance(item.get("sources"), list),
                 "each packet item requires a sources list")
        _require(not any("system_decision" in key for key in item),
                 "packet items must not contain system decisions")
    return data


def load_key(path, packet_ids):
    data = _read_object(path, "key file")
    _require(data.get("schema_version") == SCHEMA_VERSION, "key schema_version must be 1")
    _require(data.get("kind") == KIND_KEY, "file is not an annotation key")
    mapping = data.get("mapping")
    _require(isinstance(mapping, list) and mapping, "key mapping must be a nonempty list")
    by_id = {}
    for row in mapping:
        _require(isinstance(row, dict), "key rows must be objects")
        identifier = row.get("item_id")
        _require(identifier in packet_ids, "key references an item not in the packet")
        _require(identifier not in by_id, "key item ids must be unique")
        _require(isinstance(row.get("category"), str) and row["category"],
                 "key rows require a category")
        _require(row.get("system_decision") in SYSTEM_DECISIONS,
                 "key system_decision must be accept or reject")
        by_id[identifier] = row
    _require(set(by_id) == set(packet_ids), "key must cover every packet item exactly")
    return by_id


def load_annotations(path, packet_sha, packet_ids):
    data = _read_object(path, "annotation file")
    _require(data.get("schema_version") == SCHEMA_VERSION,
             "annotation schema_version must be 1")
    _require(data.get("kind") == KIND_ANNOTATIONS, "file is not an annotation file")
    annotator = data.get("annotator")
    _require(isinstance(annotator, str) and annotator.strip(),
             "annotation file requires a nonempty annotator name")
    _require(data.get("packet_sha256") == packet_sha,
             "annotation packet_sha256 does not match the packet")
    items = data.get("items")
    _require(isinstance(items, list) and items, "annotation items must be a nonempty list")
    by_id = {}
    for row in items:
        _require(isinstance(row, dict), "annotation rows must be objects")
        identifier = row.get("item_id")
        _require(identifier in packet_ids, "annotation references an item not in the packet")
        _require(identifier not in by_id, "annotation item ids must be unique")
        _require(row.get("verdict") in VERDICTS, "verdict must be accept, reject or uncertain")
        citation_ok = row.get("citation_ok")
        _require(citation_ok is None or isinstance(citation_ok, bool),
                 "citation_ok must be true, false or null")
        error_types = row.get("error_types", [])
        _require(isinstance(error_types, list)
                 and all(value in ERROR_TYPES for value in error_types),
                 "error_types must use the documented taxonomy")
        _require(not (row["verdict"] == "reject" and not error_types),
                 "reject annotations require at least one error type")
        notes = row.get("notes")
        _require(notes is None or isinstance(notes, str), "notes must be a string")
        by_id[identifier] = row
    _require(set(by_id) == set(packet_ids),
             "annotations must cover every packet item exactly")
    return data


def _ratio(numerator, denominator):
    return round(numerator / denominator, 6) if denominator else None


def score(packet_path, key_path, annotations_path):
    packet = load_packet(packet_path)
    packet_ids = [item["item_id"] for item in packet["items"]]
    key = load_key(key_path, set(packet_ids))
    annotations = load_annotations(annotations_path, _sha256(packet_path), set(packet_ids))
    annotation_by_id = {row["item_id"]: row for row in annotations["items"]}

    rows = []
    cells = Counter()
    error_types = Counter()
    categories = {}
    citation_false = 0
    citation_unjudged = 0
    for identifier in packet_ids:
        row = annotation_by_id[identifier]
        mapping = key[identifier]
        verdict = row["verdict"]
        decision = mapping["system_decision"]
        if verdict == "uncertain":
            cell = "uncertain"
        elif decision == "accept" and verdict == "accept":
            cell = "true_accept"
        elif decision == "accept" and verdict == "reject":
            cell = "false_assurance"
        elif decision == "reject" and verdict == "accept":
            cell = "false_alarm"
        else:
            cell = "true_reject"
        cells[cell] += 1
        if row.get("citation_ok") is False:
            citation_false += 1
        elif row.get("citation_ok") is None:
            citation_unjudged += 1
        if verdict == "reject":
            error_types.update(row.get("error_types", []))
        category = mapping["category"]
        bucket = categories.setdefault(category, Counter())
        bucket[cell] += 1
        bucket["total"] += 1
        rows.append({
            "item_id": identifier,
            "source_id": mapping.get("source_id"),
            "category": category,
            "system_decision": decision,
            "verdict": verdict,
            "cell": cell,
            "citation_ok": row.get("citation_ok"),
            "error_types": row.get("error_types", []),
        })

    total = len(rows)
    true_accept = cells["true_accept"]
    false_assurance = cells["false_assurance"]
    false_alarm = cells["false_alarm"]
    true_reject = cells["true_reject"]
    uncertain = cells["uncertain"]
    system_accepts = true_accept + false_assurance
    system_rejects = true_reject + false_alarm
    independent_accepts = true_accept + false_alarm
    independent_rejects = true_reject + false_assurance
    decided = total - uncertain
    gate_passed = false_assurance == 0 and uncertain == 0

    return {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND_SCORE,
        "assessment": "operator_supplied_blind_annotation_scoring",
        "packet_sha256": _sha256(packet_path),
        "key_sha256": _sha256(key_path),
        "annotations_sha256": _sha256(annotations_path),
        "annotator": annotations["annotator"],
        "independence_verified": False,
        "provider_validation": "not_assessed",
        "real_world_accuracy": "not_verified_by_this_tool",
        "sensitive_production_ready": False,
        "warning": (
            "Scores reflect the operator-supplied packet, documents and labels. "
            "This tool cannot verify annotator independence, document "
            "representativeness or legal correctness. Zero false assurance on a "
            "small sample is not proof of safety; report counts and the rule of "
            "three, and never treat this output as production authorization."
        ),
        "metrics": {
            "items": total,
            "annotated": total,
            "decided": decided,
            "undecidable": uncertain,
            "true_accept": true_accept,
            "false_assurance": false_assurance,
            "false_alarm": false_alarm,
            "true_reject": true_reject,
            "system_accepts": system_accepts,
            "system_rejects": system_rejects,
            "independent_accepts": independent_accepts,
            "independent_rejects": independent_rejects,
            "false_assurance_rate": _ratio(false_assurance, system_accepts),
            "false_alarm_rate": _ratio(false_alarm, system_rejects),
            "acceptance_recall": _ratio(true_accept, independent_accepts),
            "rejection_recall": _ratio(true_reject, independent_rejects),
            "accuracy": _ratio(true_accept + true_reject, decided),
            "citation_flagged": citation_false,
            "citation_unjudged": citation_unjudged,
        },
        "confusion": {key_name: cells[key_name] for key_name in (
            "true_accept", "false_assurance", "false_alarm", "true_reject", "uncertain")},
        "error_types": dict(sorted(error_types.items())),
        "categories": {
            name: dict(sorted(counts.items())) for name, counts in sorted(categories.items())
        },
        "readiness": {
            "gate": "passed" if gate_passed else "failed",
            "false_assurance": false_assurance,
            "undecidable": uncertain,
            "scope": "sample-level safety screen only; not legal or production clearance",
        },
        "items": rows,
    }


def _cohen_kappa(pairs):
    total = len(pairs)
    if not total:
        return None
    labels = {left for left, _ in pairs} | {right for _, right in pairs}
    observed = sum(left == right for left, right in pairs) / total
    left_counts = Counter(left for left, _ in pairs)
    right_counts = Counter(right for _, right in pairs)
    expected = sum((left_counts[label] / total) * (right_counts[label] / total)
                   for label in labels)
    if expected >= 1.0:
        return 1.0 if observed == 1.0 else None
    return round((observed - expected) / (1.0 - expected), 6)


def agreement(packet_path, annotation_paths):
    _require(len(annotation_paths) >= 2, "agreement requires at least two annotation files")
    packet = load_packet(packet_path)
    packet_ids = [item["item_id"] for item in packet["items"]]
    packet_sha = _sha256(packet_path)
    annotators = []
    for path in annotation_paths:
        annotators.append(load_annotations(path, packet_sha, set(packet_ids)))
    names = [data["annotator"] for data in annotators]
    _require(len(set(names)) == len(names), "annotator names must be distinct")

    verdicts = {
        data["annotator"]: {row["item_id"]: row["verdict"] for row in data["items"]}
        for data in annotators
    }
    disagreements = [
        {"item_id": identifier,
         "verdicts": {name: verdicts[name][identifier] for name in names}}
        for identifier in packet_ids
        if len({verdicts[name][identifier] for name in names}) > 1
    ]
    unanimous = sum(
        len({verdicts[name][identifier] for name in names}) == 1
        for identifier in packet_ids
    )
    pairwise = []
    for left in range(len(names)):
        for right in range(left + 1, len(names)):
            pairs = [(verdicts[names[left]][identifier], verdicts[names[right]][identifier])
                     for identifier in packet_ids]
            matches = sum(a == b for a, b in pairs)
            pairwise.append({
                "a": names[left],
                "b": names[right],
                "items": len(pairs),
                "percent_agreement": _ratio(matches, len(pairs)),
                "cohen_kappa": _cohen_kappa(pairs),
            })

    return {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND_AGREEMENT,
        "packet_sha256": packet_sha,
        "annotators": names,
        "items": len(packet_ids),
        "unanimous": unanimous,
        "unanimous_rate": _ratio(unanimous, len(packet_ids)),
        "disagreements": disagreements,
        "pairwise": pairwise,
        "warning": (
            "Agreement is not correctness. Resolve disagreements by adjudication "
            "before scoring; keep this pre-adjudication report with the final file."
        ),
    }


def _guard_overwrite(paths, force):
    if force:
        return
    for path in paths:
        _require(not Path(path).exists(), f"refusing to overwrite existing file: {Path(path).name}")


def cmd_packet(args):
    if args.from_outputs and (args.from_gold or args.from_report):
        raise KitError("use either --from-outputs or --from-gold with --from-report")
    if args.from_outputs:
        outputs = load_outputs(args.from_outputs)
    else:
        if not (args.from_gold and args.from_report):
            raise KitError("--from-gold and --from-report are required together")
        outputs = join_gold_report(args.from_gold, args.from_report)
    _guard_overwrite([args.out, args.key], args.force)
    seed = args.seed if args.seed is not None else secrets.randbits(63)
    packet, key = build_packet(outputs, seed)
    _write_json(args.out, packet)
    _write_json(args.key, key)
    _emit({
        "schema_version": SCHEMA_VERSION,
        "kind": "packet_built",
        "items": len(packet["items"]),
        "packet": str(args.out),
        "key": str(args.key),
        "packet_sha256": _sha256(args.out),
        "blinding_seed": str(seed),
    })
    return 0


def cmd_agreement(args):
    report = agreement(args.packet, args.annotations)
    if args.output:
        _write_json(args.output, report)
    _emit(report)
    return 0


def cmd_score(args):
    report = score(args.packet, args.key, args.annotations)
    if args.output:
        _write_json(args.output, report)
    _emit(report)
    if args.strict and report["readiness"]["gate"] != "passed":
        return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    packet = subparsers.add_parser("packet", help="build a blinded annotation packet and key")
    packet.add_argument("--from-outputs", type=Path,
                        help="system outputs JSON with ids, answers, sources, system_decision")
    packet.add_argument("--from-gold", type=Path,
                        help="gold file joined with a report (dry-run convenience)")
    packet.add_argument("--from-report", type=Path,
                        help="evaluate_pilot_safety report joined with gold")
    packet.add_argument("--out", type=Path, required=True, help="packet output path")
    packet.add_argument("--key", type=Path, required=True, help="key output path")
    packet.add_argument("--seed", type=int, help="blinding seed; recorded, not secret")
    packet.add_argument("--force", action="store_true", help="overwrite packet/key if present")

    agreement_parser = subparsers.add_parser(
        "agreement", help="compute pre-adjudication inter-annotator agreement")
    agreement_parser.add_argument("--packet", type=Path, required=True)
    agreement_parser.add_argument("--annotations", type=Path, nargs="+", required=True)
    agreement_parser.add_argument("--output", type=Path)

    scorer = subparsers.add_parser("score", help="score final annotations against system decisions")
    scorer.add_argument("--packet", type=Path, required=True)
    scorer.add_argument("--key", type=Path, required=True)
    scorer.add_argument("--annotations", type=Path, required=True)
    scorer.add_argument("--output", type=Path)
    scorer.add_argument("--strict", action="store_true",
                        help="exit 1 when the sample safety gate fails")

    args = parser.parse_args(argv)
    try:
        if args.command == "packet":
            return cmd_packet(args)
        if args.command == "agreement":
            return cmd_agreement(args)
        return cmd_score(args)
    except KitError as error:
        _emit({"schema_version": SCHEMA_VERSION, "kind": KIND_ERROR, "error": str(error)})
        return 2
    except OSError as error:
        _emit({"schema_version": SCHEMA_VERSION, "kind": KIND_ERROR,
               "error": f"file operation failed: {type(error).__name__}"})
        return 2
    except Exception as error:  # Never echo arbitrary exception text into reports.
        _emit({"schema_version": SCHEMA_VERSION, "kind": KIND_ERROR,
               "error": f"unexpected failure: {type(error).__name__}"})
        return 2


if __name__ == "__main__":
    sys.exit(main())
