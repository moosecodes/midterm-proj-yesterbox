"""Yesterbox assessment evaluation. Standard-library-only offline scoring.

Run: python -m evaluation.evaluate score --gold evaluation/fixtures.jsonl --pred evaluation/demo_predictions.jsonl
Never imports Gmail or OpenAI, never sends or writes Gmail messages.
"""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import re
import sys

CATEGORIES = (
    "Urgent & High-Priority Emails",
    "Deadline-Driven Emails",
    "Routine Updates & Check-ins",
    "Non-Urgent Informational Emails",
    "Personal & Social Emails",
    "Spam/Unimportant Emails",
)
PRIORITIES = ("high", "medium", "low")
FIELDS = {"category", "priority", "needs_reply", "summary", "recommended_action", "deadline"}
GOLD_REQUIRED = {"id", "input", "expected"}
PRED_REQUIRED = {"id", "assessment"}


class DatasetError(ValueError):
    pass


def validate_assessment(value: object) -> dict:
    if not isinstance(value, dict) or set(value) != FIELDS:
        raise DatasetError("assessment must have exactly category, priority, needs_reply, summary, recommended_action, deadline")
    if value["category"] not in CATEGORIES or not isinstance(value["category"], str):
        raise DatasetError("invalid category")
    if value["priority"] not in PRIORITIES or not isinstance(value["priority"], str):
        raise DatasetError("invalid priority")
    if type(value["needs_reply"]) is not bool:
        raise DatasetError("needs_reply must be a boolean")
    if any(not isinstance(value[k], str) or not value[k].strip() for k in ("summary", "recommended_action")):
        raise DatasetError("summary and recommended_action must be nonempty strings")
    deadline = value["deadline"]
    if deadline is not None:
        if not isinstance(deadline, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", deadline):
            raise DatasetError("deadline must be YYYY-MM-DD or null")
        try:
            date.fromisoformat(deadline)
        except ValueError as exc:
            raise DatasetError("deadline is not a real date") from exc
    return value


def load_jsonl(path: str | Path, *, mode: str) -> dict[str, dict]:
    rows: dict[str, dict] = {}
    with open(path, encoding="utf-8") as stream:
        for lineno, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise DatasetError(f"{path}:{lineno}: invalid JSON") from exc
            if not isinstance(record, dict):
                raise DatasetError(f"{path}:{lineno}: row must be an object")
            required = GOLD_REQUIRED if mode == "gold" else PRED_REQUIRED
            if not required <= record.keys() or not isinstance(record.get("id"), str) or not record["id"]:
                raise DatasetError(f"{path}:{lineno}: missing required fields")
            ident = record["id"]
            if ident in rows:
                raise DatasetError(f"{path}:{lineno}: duplicate id {ident!r}")
            if mode == "gold":
                inp = record["input"]
                expected = record["expected"]
                if not isinstance(inp, dict) or not all(isinstance(inp.get(k), str) for k in ("sender", "subject", "body", "date_received")):
                    raise DatasetError(f"{path}:{lineno}: input needs string sender/subject/body/date_received")
                if not isinstance(expected, dict) or not {"category", "priority", "needs_reply", "deadline"} <= expected.keys():
                    raise DatasetError(f"{path}:{lineno}: incomplete gold labels")
                if expected["category"] not in CATEGORIES or expected["priority"] not in PRIORITIES or type(expected["needs_reply"]) is not bool:
                    raise DatasetError(f"{path}:{lineno}: invalid gold labels")
                deadline = expected["deadline"]
                if deadline is not None:
                    if not isinstance(deadline, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", deadline):
                        raise DatasetError(f"{path}:{lineno}: invalid gold deadline")
                    try:
                        date.fromisoformat(deadline)
                    except ValueError as exc:
                        raise DatasetError(f"{path}:{lineno}: invalid gold calendar date") from exc
                if "tags" in record and (not isinstance(record["tags"], list) or any(not isinstance(t, str) for t in record["tags"])):
                    raise DatasetError(f"{path}:{lineno}: tags must be strings")
            else:
                # Keep malformed predictions as per-row errors rather than failing the entire run.
                if "error" not in record:
                    try:
                        validate_assessment(record["assessment"])
                    except (DatasetError, KeyError, TypeError):
                        record = {"id": ident, "error": "invalid_assessment"}
                elif not isinstance(record["error"], str):
                    raise DatasetError(f"{path}:{lineno}: error must be a string")
            rows[ident] = record
    if not rows:
        raise DatasetError(f"{path}: empty dataset")
    return rows


def classification_metrics(pairs: list[tuple], labels: tuple) -> dict:
    by_class = {}
    for label in labels:
        tp = sum(g == label and p == label for g, p in pairs)
        fp = sum(g != label and p == label for g, p in pairs)
        fn = sum(g == label and p != label for g, p in pairs)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        by_class[str(label).lower() if isinstance(label, bool) else str(label)] = {
            "support": sum(g == label for g, _ in pairs),
            "precision": round(precision, 4), "recall": round(recall, 4), "f1": round(f1, 4),
        }
    return {"accuracy": round(sum(g == p for g, p in pairs) / len(pairs), 4) if pairs else 0.0,
            "macro_f1": round(sum(v["f1"] for v in by_class.values()) / len(labels), 4), "per_class": by_class}


def evaluate(gold: dict, predictions: dict) -> dict:
    ids = set(gold)
    unknown = sorted(set(predictions) - ids)
    if unknown:
        raise DatasetError(f"Predictions contain unknown IDs: {', '.join(unknown[:5])}")
    valid = {i: predictions[i]["assessment"] for i in gold if i in predictions and "assessment" in predictions[i] and "error" not in predictions[i]}
    invalid = sorted(ids - set(valid))
    # Unassessed cases count as incorrect for all classification metrics; never inflate coverage.
    def score_field(field, labels):
        return classification_metrics([(gold[i]["expected"][field], valid[i][field] if i in valid else None) for i in gold], labels)
    # Comparison for missing predictions is always false, including null gold deadlines.
    date_exact = sum(i in valid and gold[i]["expected"]["deadline"] == valid[i]["deadline"] for i in gold)
    presence = classification_metrics([(gold[i]["expected"]["deadline"] is not None,
                                        (valid[i]["deadline"] is not None) if i in valid else None) for i in gold], (True, False))
    slices = {}
    tags = sorted({tag for row in gold.values() for tag in row.get("tags", [])})
    for tag in tags:
        subset = [i for i in gold if tag in gold[i].get("tags", [])]
        slices[tag] = {"count": len(subset), "coverage": round(sum(i in valid for i in subset) / len(subset), 4),
                       "reply_accuracy": round(sum(i in valid and gold[i]["expected"]["needs_reply"] == valid[i]["needs_reply"] for i in subset) / len(subset), 4)}
    return {"total": len(gold), "valid": len(valid), "missing_or_invalid": len(invalid),
            "coverage": round(len(valid) / len(gold), 4), "missing_or_invalid_ids": invalid,
            "priority": score_field("priority", PRIORITIES),
            "category": score_field("category", CATEGORIES),
            "needs_reply": score_field("needs_reply", (True, False)),
            "deadline_presence": presence,
            "deadline_exact_accuracy": round(date_exact / len(gold), 4),
            "slices": slices,
            "human_review_required": ["summary factual grounding", "recommended_action correctness", "harmful or unnecessary reply recommendations"]}


def check_gates(report: dict, gates: dict) -> list[str]:
    keys = {"min_coverage": report["coverage"],
            "min_reply_f1": report["needs_reply"]["per_class"]["true"]["f1"],
            "min_priority_macro_f1": report["priority"]["macro_f1"],
            "min_deadline_exact_accuracy": report["deadline_exact_accuracy"]}
    unknown = set(gates) - set(keys)
    if unknown:
        raise DatasetError(f"Unknown gates: {sorted(unknown)}")
    errors = []
    for key, value in gates.items():
        if type(value) not in (int, float) or not 0 <= value <= 1:
            raise DatasetError(f"Gate {key} must be between 0 and 1")
        if keys[key] < value:
            errors.append(f"{key}: actual={keys[key]:.4f}, required={value:.4f}")
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only Yesterbox AI assessment evaluator")
    sub = parser.add_subparsers(dest="command", required=True)
    score = sub.add_parser("score", help="Score precomputed JSONL predictions; no AI/Gmail calls")
    score.add_argument("--gold", required=True)
    score.add_argument("--pred", required=True)
    score.add_argument("--output", help="Optional report JSON file")
    score.add_argument("--gates", help="Optional JSON threshold configuration; fails with exit 2 when unmet")
    args = parser.parse_args(argv)
    try:
        gold, pred = load_jsonl(args.gold, mode="gold"), load_jsonl(args.pred, mode="pred")
        report = evaluate(gold, pred)
        errors = check_gates(report, json.loads(Path(args.gates).read_text(encoding="utf-8"))) if args.gates else []
        report["gates_passed"] = not errors
        report["gate_failures"] = errors
        rendered = json.dumps(report, indent=2, ensure_ascii=False)
        print(rendered)
        if args.output:
            Path(args.output).write_text(rendered + "\n", encoding="utf-8")
        return 2 if errors else 0
    except (DatasetError, OSError, ValueError) as exc:
        print(f"Evaluation error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
