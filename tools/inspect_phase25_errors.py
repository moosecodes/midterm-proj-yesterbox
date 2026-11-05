import json

def load(path):
    with open(path) as f:
        return {
            row["id"]: row
            for line in f
            if (row := json.loads(line))
        }

gold = load("evaluation/fixtures_phase25.jsonl")
pred = load(".yesterbox_cache/phase25b_predictions.jsonl")

errors = []

for ident, case in gold.items():
    expected = case["expected"]
    prediction = pred.get(ident, {}).get("assessment", {})

    for field in ("priority", "category"):
        if expected.get(field) != prediction.get(field):
            errors.append((ident, field, expected.get(field), prediction.get(field)))

print(f"Classification disagreements: {len(errors)}\n")

for ident, field, expected, actual in errors:
    case = gold[ident]
    assessment = pred.get(ident, {}).get("assessment", {})

    print(f"CASE: {ident}")
    print(f"FIELD: {field}")
    print(f"EXPECTED: {expected}")
    print(f"PREDICTED: {actual}")
    print(f"SUBJECT: {case['input'].get('subject')}")
    print(f"BODY: {case['input'].get('body')}")
    print(f"AI SUMMARY: {assessment.get('summary')}")
    print(f"AI ACTION: {assessment.get('recommended_action')}")
    print("-" * 70)
