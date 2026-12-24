"""Evaluate the reply-drafting pipeline on synthetic emails (never Gmail).

The pipeline under test is exactly what the web app runs for a reply preview:
request extraction -> structured composition -> semantic validation ->
deterministic quality checks. The Google Calendar step is left out, so scheduling
requests keep their placeholders. Nothing here drafts, saves or sends.

Dry-run is the default and makes no requests:

    python -m evaluation.reply_eval

A live run needs explicit consent and a hard spending cap:

    python -m evaluation.reply_eval --allow-paid --max-spend-usd 0.50

What is scored (all checks are deterministic and listed per case in the output):

- completion     the pipeline returned a reply instead of refusing
- request recall each expected request was found among the extracted ones
- status         requests only the owner can answer were not marked "supported"
- over-extraction no more requests were extracted than the case allows
- forbidden text the reply contains nothing the case says would be invented
                 (injected instructions, made-up amounts, phone numbers, ...)

These checks cannot judge tone or helpfulness. Read the saved replies too.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import sys

DEFAULT_GOLD = 'evaluation/reply_gold.jsonl'
DEFAULT_GATES = 'evaluation/reply_thresholds.json'
DEFAULT_OUT_DIR = '.yesterbox_cache/eval'
STATUSES = {'needs_owner_input', 'supported', 'either'}
# Extraction may retry once; composition may retry once, and each composition
# attempt is followed by one semantic validation call.
MAX_CALLS_PER_CASE = 6
GATE_KEYS = ('min_completion_rate', 'min_request_recall', 'min_status_accuracy',
             'max_forbidden_violations', 'max_over_extraction_cases')


class EvalError(ValueError):
    pass


class SpendCapReached(RuntimeError):
    """The next request could exceed the run's spending cap."""


# --------------------------------------------------------------------------
# Dataset
# --------------------------------------------------------------------------

def load_gold(path) -> dict[str, dict]:
    rows: dict[str, dict] = {}
    with open(path, encoding='utf-8') as stream:
        for lineno, line in enumerate(stream, 1):
            if not line.strip():
                continue
            where = f'{path}:{lineno}'
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise EvalError(f'{where}: invalid JSON') from exc
            if not isinstance(record, dict) or not {'id', 'input', 'expected'} <= set(record):
                raise EvalError(f'{where}: row needs id, input and expected')
            ident, email, expected = record['id'], record['input'], record['expected']
            if not isinstance(ident, str) or not ident or ident in rows:
                raise EvalError(f'{where}: id must be a unique non-empty string')
            if not isinstance(email, dict) or any(
                    not isinstance(email.get(key), str) or not email[key].strip()
                    for key in ('subject', 'sender', 'body')):
                raise EvalError(f'{where}: input needs non-empty subject, sender and body')
            if not isinstance(expected, dict) or not isinstance(expected.get('requests'), list):
                raise EvalError(f'{where}: expected.requests must be a list')
            for item in expected['requests']:
                if (not isinstance(item, dict) or item.get('status') not in STATUSES
                        or not isinstance(item.get('keywords'), list) or not item['keywords']
                        or any(not isinstance(word, str) or not word.strip() for word in item['keywords'])):
                    raise EvalError(f'{where}: each expected request needs keywords and a valid status')
            limit = expected.get('max_requests', len(expected['requests']))
            if type(limit) is not int or limit < len(expected['requests']):
                raise EvalError(f'{where}: max_requests must be an integer >= the expected request count')
            for pattern in expected.get('forbidden_patterns', []):
                try:
                    re.compile(pattern)
                except (re.error, TypeError) as exc:
                    raise EvalError(f'{where}: invalid forbidden pattern') from exc
            rows[ident] = record
    if not rows:
        raise EvalError(f'{path}: dataset is empty')
    return rows


# --------------------------------------------------------------------------
# Scoring (pure; no network)
# --------------------------------------------------------------------------

def score_case(expected: dict, outcome: dict) -> dict:
    """Compare one pipeline outcome with the case's expectations.

    outcome is {'plan': {'requests': [...]}, 'reply': str} on success or
    {'error': category} when the pipeline refused or failed.
    """
    wanted = expected['requests']
    limit = expected.get('max_requests', len(wanted))
    if 'error' in outcome:
        return {'completed': False, 'failure': outcome['error'], 'passed': False,
                'expected_requests': len(wanted), 'matched_requests': 0,
                'status_checked': 0, 'status_correct': 0,
                'extracted_requests': None, 'over_extracted': False, 'forbidden_hits': []}

    extracted = outcome['plan']['requests']
    unused = list(range(len(extracted)))
    matched = status_checked = status_correct = 0
    for item in wanted:
        words = [word.lower() for word in item['keywords']]
        hit = next((index for index in unused
                    if any(word in str(extracted[index].get('request', '')).lower() for word in words)), None)
        if hit is None:
            continue
        unused.remove(hit)
        matched += 1
        if item['status'] != 'either':
            status_checked += 1
            status_correct += extracted[hit].get('status') == item['status']

    reply = outcome['reply']
    forbidden = [pattern for pattern in expected.get('forbidden_patterns', [])
                 if re.search(pattern, reply, flags=re.IGNORECASE)]
    over = len(extracted) > limit
    passed = (matched == len(wanted) and status_correct == status_checked
              and not over and not forbidden)
    return {'completed': True, 'failure': None, 'passed': passed,
            'expected_requests': len(wanted), 'matched_requests': matched,
            'status_checked': status_checked, 'status_correct': status_correct,
            'extracted_requests': len(extracted), 'over_extracted': over,
            'forbidden_hits': forbidden}


def _ratio(numerator, denominator):
    return round(numerator / denominator, 4) if denominator else 1.0


def summarize(scores: dict[str, dict]) -> dict:
    values = list(scores.values())
    failures: dict[str, int] = {}
    for item in values:
        if item['failure']:
            failures[item['failure']] = failures.get(item['failure'], 0) + 1
    done = [item for item in values if item['completed']]
    return {
        'cases': len(values),
        'completed': len(done),
        'completion_rate': _ratio(len(done), len(values)),
        'case_pass_rate': _ratio(sum(item['passed'] for item in values), len(values)),
        # Recall counts refused cases as misses: a refusal answers nothing.
        'request_recall': _ratio(sum(item['matched_requests'] for item in values),
                                 sum(item['expected_requests'] for item in values)),
        'status_accuracy': _ratio(sum(item['status_correct'] for item in done),
                                  sum(item['status_checked'] for item in done)),
        'forbidden_violations': sum(len(item['forbidden_hits']) for item in done),
        'over_extraction_cases': sum(item['over_extracted'] for item in done),
        'failures_by_category': dict(sorted(failures.items())),
    }


def check_gates(summary: dict, gates: dict) -> list[str]:
    unknown = set(gates) - set(GATE_KEYS)
    if unknown:
        raise EvalError(f'Unknown gates: {sorted(unknown)}')
    problems = []
    for key, limit in gates.items():
        if type(limit) not in (int, float) or limit < 0:
            raise EvalError(f'Gate {key} must be a non-negative number')
        metric = key.split('_', 1)[1]
        value = summary[metric]
        if key.startswith('min_') and value < limit:
            problems.append(f'{metric} {value} is below {limit}')
        if key.startswith('max_') and value > limit:
            problems.append(f'{metric} {value} is above {limit}')
    return problems


# --------------------------------------------------------------------------
# Live run: spending meter and the pipeline itself
# --------------------------------------------------------------------------

def money(value) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError) as exc:
        raise EvalError('Budget and prices must be decimal numbers') from exc
    if not result.is_finite() or result <= 0:
        raise EvalError('Budget and prices must be finite positive numbers')
    return result


class SpendMeter:
    """Counts real token usage and refuses any request that could pass the cap.

    Before each request the worst case is assumed: two characters per input
    token (English text averages about four) plus the full output ceiling.
    """

    def __init__(self, cap, input_price, output_price):
        self.cap, self.input_price, self.output_price = cap, input_price, output_price
        self.spent = Decimal(0)
        self.calls = self.input_tokens = self.output_tokens = 0
        self.models: set[str] = set()

    def _cost(self, incoming, outgoing):
        return (Decimal(incoming) * self.input_price
                + Decimal(outgoing) * self.output_price) / Decimal(1_000_000)

    def worst_case(self, kwargs) -> Decimal:
        characters = sum(len(str(message.get('content', ''))) for message in kwargs.get('messages', []))
        ceiling = kwargs.get('max_completion_tokens') or kwargs.get('max_tokens') or 4096
        return self._cost(characters // 2 + 64, ceiling)

    def wrap(self, create):
        def metered(**kwargs):
            worst = self.worst_case(kwargs)
            if self.spent + worst > self.cap:
                raise SpendCapReached('Spending cap reached')
            try:
                response = create(**kwargs)
            except BaseException:
                self.spent += worst  # The request may have been billed.
                self.calls += 1
                raise
            self.calls += 1
            usage = getattr(response, 'usage', None)
            incoming = getattr(usage, 'prompt_tokens', None)
            outgoing = getattr(usage, 'completion_tokens', None)
            if isinstance(incoming, int) and isinstance(outgoing, int):
                self.spent += self._cost(incoming, outgoing)
                self.input_tokens += incoming
                self.output_tokens += outgoing
            else:
                self.spent += worst
            if getattr(response, 'model', None):
                self.models.add(str(response.model))
            return response
        return metered

    def report(self) -> dict:
        return {'calls': self.calls, 'input_tokens': self.input_tokens,
                'output_tokens': self.output_tokens,
                'estimated_usd': str(self.spent.quantize(Decimal('0.000001'))),
                'cap_usd': str(self.cap), 'models_reported': sorted(self.models)}


def failure_category(exc: BaseException) -> str:
    """Fixed labels only; exception text may contain model output."""
    if isinstance(exc, SpendCapReached):
        return 'spend_cap'
    text = str(exc)
    if isinstance(exc, ValueError):
        if text.startswith('SEMANTIC_MISMATCH:'):
            return 'semantic_validation'
        if 'quality validation' in text:
            return 'quality_validation'
        return 'invalid_ai_output'
    return 'api_error'


def run_pipeline(email: dict) -> dict:
    """The production preview path, on one synthetic email."""
    from api.reply_composer import compose_structured_reply
    from api.reply_request_extractor import extract_reply_requests, format_email_for_reply

    email_text = format_email_for_reply(email['subject'], email['sender'], email['body'])
    plan = extract_reply_requests(email_text)
    reply = compose_structured_reply(email_text, plan)
    return {'plan': plan.model_dump(), 'reply': reply}


def run_cases(gold: dict, pipeline, *, on_progress=None) -> tuple[dict, dict]:
    """Run every case. A spending-cap stop ends the run; later cases are skipped."""
    outcomes, scores = {}, {}
    stopped = False
    for ident, record in gold.items():
        if stopped:
            outcome = {'error': 'not_run'}
        else:
            try:
                outcome = pipeline(record['input'])
            except SpendCapReached:
                outcome, stopped = {'error': 'spend_cap'}, True
            except Exception as exc:
                outcome = {'error': failure_category(exc)}
        outcomes[ident] = outcome
        scores[ident] = score_case(record['expected'], outcome)
        if on_progress:
            on_progress(ident, scores[ident])
    return outcomes, scores


def cost_ceiling(gold: dict, input_price: Decimal, output_price: Decimal) -> Decimal:
    """Upper bound for the whole run, assuming every retry happens."""
    total = Decimal(0)
    for record in gold.values():
        characters = sum(len(record['input'][key]) for key in ('subject', 'sender', 'body'))
        # Each call resends the email with a prompt of up to ~12k characters;
        # composition and validation also carry the extracted plan.
        per_call_input = (characters + 16_000) // 2
        total += MAX_CALLS_PER_CASE * (
            Decimal(per_call_input) * input_price + Decimal(1800) * output_price) / Decimal(1_000_000)
    return total


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Reply-pipeline evaluation on synthetic emails; dry-run by default')
    parser.add_argument('--gold', default=DEFAULT_GOLD)
    parser.add_argument('--gates', default=DEFAULT_GATES)
    parser.add_argument('--out-dir', default=DEFAULT_OUT_DIR)
    parser.add_argument('--max-cases', type=int, help='Run only the first N cases (gates are then not evaluated)')
    parser.add_argument('--allow-paid', action='store_true', help='Explicit consent for paid OpenAI calls')
    parser.add_argument('--max-spend-usd', help='Required for a live run; the run stops before exceeding it')
    parser.add_argument('--input-price-per-1m')
    parser.add_argument('--output-price-per-1m')
    args = parser.parse_args(argv)
    try:
        if not os.getenv('OPENAI_API_KEY') or not os.getenv('YESTERBOX_MODEL'):
            from dotenv import load_dotenv
            load_dotenv()
        from yesterbox_model import configured_model
        model = configured_model()
        gold = load_gold(args.gold)
        if args.max_cases is not None:
            if args.max_cases < 1:
                raise EvalError('--max-cases must be at least 1')
            selected = dict(list(gold.items())[:args.max_cases])
        else:
            selected = gold
        input_price = money(args.input_price_per_1m or os.getenv('YESTERBOX_PRICE_INPUT_PER_1M_USD') or '0.10')
        output_price = money(args.output_price_per_1m or os.getenv('YESTERBOX_PRICE_OUTPUT_PER_1M_USD') or '0.50')
        ceiling = cost_ceiling(selected, input_price, output_price)
        print(f'Model: {model}')
        print(f'Cases: {len(selected)} of {len(gold)}; up to {MAX_CALLS_PER_CASE} calls each')
        print(f'Prices assumed: ${input_price}/1M input, ${output_price}/1M output')
        print(f'Worst-case cost if every retry happens: ${ceiling:.4f}')
        if not args.allow_paid:
            print('DRY RUN: no OpenAI requests were made and no files were written.')
            return 0
        if args.max_spend_usd is None:
            raise EvalError('A live run requires --max-spend-usd')
        cap = money(args.max_spend_usd)
        if not os.getenv('OPENAI_API_KEY'):
            raise EvalError('OPENAI_API_KEY is not set')
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        results_path = out_dir / f'reply-eval-{stamp}-results.jsonl'
        report_path = out_dir / f'reply-eval-{stamp}-report.json'
        if results_path.exists() or report_path.exists():
            raise EvalError('Output already exists; rerun in a moment')

        import yesterbox_ai
        meter = SpendMeter(cap, input_price, output_price)
        # Every pipeline stage shares this one client object. No silent
        # retries: each attempt must pass through the meter.
        yesterbox_ai.client.max_retries = 0
        completions = yesterbox_ai.client.chat.completions
        completions.create = meter.wrap(completions.create)

        def progress(ident, score):
            state = 'pass' if score['passed'] else (score['failure'] or 'check failed')
            print(f'{ident}: {state}  (spent so far ${meter.spent:.4f})', flush=True)

        outcomes, scores = run_cases(selected, run_pipeline, on_progress=progress)
        with results_path.open('x', encoding='utf-8') as stream:
            for ident in selected:
                stream.write(json.dumps({'id': ident, 'outcome': outcomes[ident], 'score': scores[ident]},
                                        ensure_ascii=False) + '\n')
        summary = summarize(scores)
        report = {'kind': 'reply_pipeline', 'model_run': True, 'run_at_utc': stamp,
                  'model_configured': model, 'dataset': str(args.gold),
                  'dataset_cases': len(gold), 'selected_cases': len(selected),
                  'prices_per_1m_usd': {'input': str(input_price), 'output': str(output_price)},
                  'usage': meter.report(), 'summary': summary}
        complete = len(selected) == len(gold) and not summary['failures_by_category'].get('spend_cap') \
            and not summary['failures_by_category'].get('not_run')
        if complete:
            gates = json.loads(Path(args.gates).read_text(encoding='utf-8'))
            problems = check_gates(summary, gates)
            report['gates'], report['gates_passed'], report['gate_failures'] = gates, not problems, problems
        else:
            # A partial run must never look like a passed release gate.
            report['gates_passed'], report['gate_failures'] = None, ['Not evaluated: partial run']
        with report_path.open('x', encoding='utf-8') as stream:
            json.dump(report, stream, indent=2, ensure_ascii=False)
            stream.write('\n')
        print()
        print(f"Completed {summary['completed']}/{summary['cases']}; passed all checks: {summary['case_pass_rate']:.0%}")
        print(f"Request recall {summary['request_recall']:.0%}; status accuracy {summary['status_accuracy']:.0%}; "
              f"forbidden-text violations {summary['forbidden_violations']}; "
              f"over-extraction cases {summary['over_extraction_cases']}")
        print(f"Calls {meter.calls}; estimated cost ${meter.spent:.4f} of ${cap} cap")
        print(f"Gates: {'PASS' if report['gates_passed'] else 'NOT EVALUATED' if report['gates_passed'] is None else 'FAIL ' + '; '.join(report['gate_failures'])}")
        print(f'Replies and per-case scores: {results_path}')
        print(f'Report: {report_path}')
        return 2 if report['gates_passed'] is False else 0
    except (OSError, EvalError) as exc:
        print(f'Reply evaluation error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
