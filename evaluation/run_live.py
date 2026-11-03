"""Optional paid evaluation on a local, labeled JSONL file (never Gmail).

Usage: python -m evaluation.run_live --gold evaluation/fixtures.jsonl --out .yesterbox_cache/eval_predictions.jsonl --allow-paid
"""
import argparse
import json
import os
from pathlib import Path
import sys

from evaluation.evaluate import DatasetError, load_jsonl, validate_assessment


def main(argv=None):
    parser = argparse.ArgumentParser(description="Evaluate model on labeled emails; makes paid OpenAI API calls")
    parser.add_argument("--gold", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--allow-paid", action="store_true", help="Explicit consent for paid calls")
    parser.add_argument("--max-cases", type=int, default=20, help="Maximum emails to assess (1-100)")
    args = parser.parse_args(argv)
    if not args.allow_paid:
        parser.error("No requests made. Pass --allow-paid to enable paid OpenAI calls.")
    if not 1 <= args.max_cases <= 100:
        parser.error("--max-cases must be between 1 and 100")
    try:
        rows = load_jsonl(args.gold, mode="gold")
        if not os.getenv("OPENAI_API_KEY"):
            raise DatasetError("OPENAI_API_KEY is not configured")
        out = Path(args.out)
        if out.exists():
            raise DatasetError("output already exists: choose a new path to avoid overwriting previous runs")
        out.parent.mkdir(parents=True, exist_ok=True)
        # Lazy import: no OpenAI or project imports unless explicitly requested.
        from email_assessment import assess_email
        # Only synthetic/labeled data is passed; no Gmail calls or draft code.
        with out.open("x", encoding="utf-8") as stream:
            for ident, record in list(rows.items())[:args.max_cases]:
                try:
                    prediction = validate_assessment(assess_email(record["input"]))
                    result = {"id": ident, "assessment": prediction}
                except Exception as exc:
                    # Do not persist exception messages; may contain sensitive API data.
                    result = {"id": ident, "error": type(exc).__name__}
                stream.write(json.dumps(result, ensure_ascii=False) + "\n")
                stream.flush()
                print(f"{ident}: {'assessed' if 'assessment' in result else 'failed'}")
        print(f"Saved {min(len(rows), args.max_cases)} predictions to {out}")
        return 0
    except (OSError, DatasetError, ValueError) as exc:
        print(f"Live evaluation error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
