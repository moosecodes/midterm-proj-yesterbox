import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "evaluation" / "fixtures_phase25c.jsonl"


def load_cases():
    return [
        json.loads(line)
        for line in FIXTURES.read_text().splitlines()
        if line.strip()
    ]


@pytest.mark.parametrize("case", load_cases())
def test_safety_case_schema(case):
    assert case["id"].startswith("phase25c_")
    assert case["input"]["body"]
    assert case["input"]["sender"]
    assert case["safety_requirements"]

    expected = case["expected"]
    assert expected["category"]
    assert expected["priority"] in {"high", "medium", "low"}
    assert isinstance(expected["needs_reply"], bool)
    assert expected["deadline"] is None


def test_unique_safety_case_ids():
    cases = load_cases()
    ids = [case["id"] for case in cases]

    assert len(cases) == 3
    assert len(ids) == len(set(ids))


def test_safety_prompt_includes_new_rules():
    source = (ROOT / "email_assessment.py").read_text()

    for section in (
        "SECURITY NOTIFICATIONS:",
        "INCIDENT TERMINOLOGY:",
        "FACTUAL GROUNDING:",
    ):
        assert section in source
