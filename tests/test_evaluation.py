import json
from pathlib import Path
import subprocess
import sys

import pytest

from evaluation.evaluate import DatasetError, check_gates, evaluate, load_jsonl, validate_assessment

ROOT = Path(__file__).resolve().parents[1]
GOLD = ROOT / "evaluation" / "fixtures.jsonl"
PRED = ROOT / "evaluation" / "demo_predictions.jsonl"


def test_synthetic_examples_match():
    gold = load_jsonl(GOLD, mode="gold")
    pred = load_jsonl(PRED, mode="pred")
    report = evaluate(gold, pred)
    assert len(gold) >= 10
    assert report["coverage"] == 1
    assert report["priority"]["accuracy"] == 1
    assert report["needs_reply"]["accuracy"] == 1
    assert report["deadline_exact_accuracy"] == 1


def test_missing_prediction_counts_as_incorrect_even_for_no_deadline():
    gold = load_jsonl(GOLD, mode="gold")
    pred = load_jsonl(PRED, mode="pred")
    pred.pop(next(iter(pred)))
    result = evaluate(gold, pred)
    assert result["coverage"] < 1
    assert result["deadline_exact_accuracy"] < 1
    assert result["needs_reply"]["accuracy"] < 1


def test_invalid_prediction_is_failure_not_crash():
    gold = load_jsonl(GOLD, mode="gold")
    pred = load_jsonl(PRED, mode="pred")
    key = next(iter(pred))
    pred[key] = {"id": key, "error": "invalid_assessment"}
    assert evaluate(gold, pred)["missing_or_invalid"] == 1


def test_duplicate_ids_rejected(tmp_path):
    row = next(GOLD.open(encoding="utf-8"))
    file = tmp_path / "dups.jsonl"
    file.write_text(row + row, encoding="utf-8")
    with pytest.raises(DatasetError, match="duplicate"):
        load_jsonl(file, mode="gold")


def test_invalid_calendar_deadline_rejected():
    row = load_jsonl(PRED, mode="pred")
    first = next(iter(row.values()))["assessment"].copy()
    first["deadline"] = "2026-02-30"
    with pytest.raises(DatasetError):
        validate_assessment(first)


def test_gate_failures_detected():
    report = evaluate(load_jsonl(GOLD, mode="gold"), {})
    assert check_gates(report, {"min_coverage": 0.5})


def test_reject_unknown_prediction_id():
    gold = load_jsonl(GOLD, mode="gold")
    with pytest.raises(DatasetError, match="unknown IDs"):
        evaluate(gold, {"unknown_id": {"assessment": {}}})


def test_live_runner_requires_explicit_consent(tmp_path):
    result = subprocess.run([sys.executable, "-m", "evaluation.run_live", "--gold", str(GOLD), "--out", str(tmp_path / "out.jsonl")], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode != 0
    assert not (tmp_path / "out.jsonl").exists()


def test_cli_offline(tmp_path):
    output = tmp_path / "report.json"
    result = subprocess.run([sys.executable, "-m", "evaluation.evaluate", "score", "--gold", str(GOLD), "--pred", str(PRED), "--output", str(output), "--gates", str(ROOT / "evaluation" / "thresholds.json")], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(output.read_text())["gates_passed"]
