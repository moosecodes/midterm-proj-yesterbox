"""Offline-first evaluation of synthetic Yesterbox emails.

No Gmail imports or writes. Dry-run is the default and has no side effects.
Live runs need BOTH --allow-paid and an explicit --max-spend-usd budget.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import sys

from evaluation.evaluate import DatasetError, check_gates, evaluate, load_jsonl

# Conservative billing envelope for the CURRENT assessor's bounded prompt and
# 800 max output tokens. Adjust this when the production prompt/model changes.
# Prices default to the YESTERBOX_PRICE_* settings, then to gpt-6-luna's.
INPUT_TOKEN_CEILING_PER_CASE = 25000
OUTPUT_TOKEN_CEILING_PER_CASE = 800
DEFAULT_GOLD = 'evaluation/fixtures_phase25.jsonl'
DEFAULT_OUT = '.yesterbox_cache/phase25b_predictions.jsonl'
DEFAULT_REPORT = '.yesterbox_cache/phase25b_report.json'


def money(value: str) -> Decimal:
    try:
        result = Decimal(value)
    except (InvalidOperation, TypeError) as exc:
        raise DatasetError('Budget and pricing must be decimal numbers') from exc
    if not result.is_finite() or result <= 0:
        raise DatasetError('Budget and pricing must be finite positive numbers')
    return result


def cost_envelope(cases: int, input_price: Decimal, output_price: Decimal) -> Decimal:
    return (Decimal(cases) * (INPUT_TOKEN_CEILING_PER_CASE * input_price
                            + OUTPUT_TOKEN_CEILING_PER_CASE * output_price)) / Decimal(1_000_000)


def run_one(row: dict) -> dict:
    """Live path only; existing assessor stays the source of model behavior."""
    import email_assessment
    # The assessor imports a copy of the client reference, so override that
    # module's reference (not just yesterbox_ai.client).
    email_assessment.client = email_assessment.client.with_options(max_retries=0)
    return email_assessment.assess_email(row)


def summarize(report: dict) -> str:
    return (f"Coverage: {report['valid']}/{report['total']} ({report['coverage']:.1%}); "
            f"priority macro-F1: {report['priority']['macro_f1']:.3f}; "
            f"reply F1: {report['needs_reply']['per_class']['true']['f1']:.3f}; "
            f"deadline exact: {report['deadline_exact_accuracy']:.1%}")


def main(argv=None):
    parser = argparse.ArgumentParser(description='Phase 2.5B synthetic email benchmark; dry-run by default')
    parser.add_argument('--gold', default=DEFAULT_GOLD)
    parser.add_argument('--out', default=DEFAULT_OUT)
    parser.add_argument('--report', default=DEFAULT_REPORT)
    parser.add_argument('--gates', default='evaluation/thresholds.json')
    parser.add_argument('--max-cases', type=int, default=26)
    parser.add_argument('--allow-paid', action='store_true')
    parser.add_argument('--max-spend-usd', help='Required for live runs; conservative budget guard')
    parser.add_argument('--input-price-per-1m', default=os.getenv('YESTERBOX_PRICE_INPUT_PER_1M_USD') or '0.10')
    parser.add_argument('--output-price-per-1m', default=os.getenv('YESTERBOX_PRICE_OUTPUT_PER_1M_USD') or '0.50')
    args = parser.parse_args(argv)
    try:
        gold = load_jsonl(args.gold, mode='gold')
        if args.max_cases < 1 or args.max_cases > 100:
            raise DatasetError('--max-cases must be 1..100')
        selected = list(gold.items())[:args.max_cases]
        input_price, output_price = money(args.input_price_per_1m), money(args.output_price_per_1m)
        envelope = cost_envelope(len(selected), input_price, output_price)
        print(f"Dataset: {len(gold)} cases; selected: {len(selected)}")
        print(f"Model price assumptions: ${input_price}/1M input, ${output_price}/1M output")
        print(f"Conservative envelope: ${envelope:.6f} (25k input + 800 output tokens/case)")
        print('Envelope is not an invoice or universal billing guarantee; verify rates/model and assessor limits.')
        if not args.allow_paid:
            print('DRY RUN: no OpenAI requests; no prediction/report files written.')
            return 0
        if args.max_spend_usd is None:
            raise DatasetError('Live benchmark requires --max-spend-usd')
        budget = money(args.max_spend_usd)
        if budget < envelope:
            raise DatasetError(f'Budget ${budget} is below conservative envelope ${envelope:.6f}; reduce --max-cases or increase explicit budget')
        if not os.getenv('OPENAI_API_KEY'):
            # Existing project uses .env; don't print its contents or secrets.
            from dotenv import load_dotenv
            load_dotenv()
        if not os.getenv('OPENAI_API_KEY'):
            raise DatasetError('OPENAI_API_KEY is not set')
        out, report_path = Path(args.out), Path(args.report)
        if out.resolve() == report_path.resolve():
            raise DatasetError('--out and --report must be different paths')
        if out.exists() or report_path.exists():
            raise DatasetError('Output or report already exists; choose fresh paths (never overwrite benchmarks)')
        out.parent.mkdir(parents=True, exist_ok=True)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        # Exclusively create output before any API calls. No Gmail paths are used.
        with out.open('x', encoding='utf-8') as stream:
            for ident, row in selected:
                try:
                    assessment = run_one(row['input'])
                    result = {'id': ident, 'assessment': assessment}
                except Exception as exc:
                    # Intentionally avoid leaking API errors or email content.
                    result = {'id': ident, 'error': type(exc).__name__}
                stream.write(json.dumps(result, ensure_ascii=False) + '\n')
                stream.flush()
                print(f"{ident}: {'assessed' if 'assessment' in result else 'failed'}")
        predictions = load_jsonl(out, mode='pred')
        report = evaluate(gold, predictions)
        report['model_run'] = True
        from yesterbox_model import configured_model
        report['model_configured'] = configured_model()
        report['run_at_utc'] = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        report['selected_count'] = len(selected)
        report['cost_envelope_usd'] = str(envelope)
        report['budget_usd'] = str(budget)
        report['prices_per_1m_usd'] = {'input': str(input_price), 'output': str(output_price)}
        report['evaluation_note'] = 'Human factual-grounding review required; scores include all gold cases, not only selected subset.'
        # Partial runs must never appear to have passed release gates.
        if len(selected) == len(gold):
            gates = json.loads(Path(args.gates).read_text(encoding='utf-8'))
            failures = check_gates(report, gates)
            report['gates_passed'] = not failures
            report['gate_failures'] = failures
        else:
            report['gates_passed'] = None
            report['gate_failures'] = ['Not evaluated: partial dataset run']
        with report_path.open('x', encoding='utf-8') as stream:
            json.dump(report, stream, indent=2, ensure_ascii=False)
            stream.write('\n')
        print(summarize(report))
        print(f'Predictions: {out}; report: {report_path}')
        return 2 if report['gates_passed'] is False else 0
    except (OSError, DatasetError, ValueError) as exc:
        print(f'Benchmark error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
