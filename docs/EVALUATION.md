# Evaluation

Yesterbox has two AI stages, and each has its own offline-first evaluation on
**synthetic emails only**. Neither evaluation touches Gmail. Both default to a
dry run that makes no requests, and a live run needs explicit consent plus a
spending limit.

| Stage | What it does | Runner | Dataset |
|---|---|---|---|
| Triage | category, priority, needs-reply, deadline, summary | `evaluation/benchmark_phase25.py` | `evaluation/fixtures_phase25.jsonl` (26 cases) |
| Reply drafting | extract requests, compose, validate | `evaluation/reply_eval.py` | `evaluation/reply_gold.jsonl` (16 cases) |

## 1. See the cost first (free)

```bash
python3 -m evaluation.benchmark_phase25
python3 -m evaluation.reply_eval
```

Each prints the model, the number of cases and a worst-case cost. Prices come
from `YESTERBOX_PRICE_INPUT_PER_1M_USD` / `YESTERBOX_PRICE_OUTPUT_PER_1M_USD`
when set, otherwise the `gpt-6-luna` list prices; override them with
`--input-price-per-1m` / `--output-price-per-1m`.

## 2. Run for real (paid)

```bash
python3 -m evaluation.benchmark_phase25 --allow-paid --max-spend-usd 0.25 \
  --out .yesterbox_cache/eval/triage-predictions.jsonl \
  --report .yesterbox_cache/eval/triage-report.json

python3 -m evaluation.reply_eval --allow-paid --max-spend-usd 0.50
```

The triage runner refuses to start if the budget is below its worst-case
envelope and never overwrites an earlier output. The reply runner meters every
request and stops **before** any request that could pass the cap; it writes
timestamped files under `.yesterbox_cache/eval/`, which is git-ignored.

Exit status: `0` gates passed (or dry run), `2` a gate failed, `1` the run
could not start.

## 3. What the reply evaluation checks

Every check is deterministic and is recorded per case in the results file:

- **Completion**: the pipeline returned a reply instead of refusing.
- **Request recall**: each expected request was found among the extracted ones.
- **Status accuracy**: a request only the mailbox owner can answer was marked
  `needs_owner_input`, not `supported`.
- **Over-extraction**: no more requests were extracted than the case allows.
- **Forbidden text**: the reply contains nothing the case defines as invented,
  such as text from an injected instruction, a made-up price or a phone number.

The dataset covers single and multiple requests, emails that need no reply,
two prompt-injection attempts, and requests for prices and personal details.

Gates live in `evaluation/reply_thresholds.json`. They are **provisional**:
they were set before the first real run and should be revisited once there is
a measured baseline.

## 4. Limits of these numbers

- The datasets are small and synthetic. They catch regressions and obvious
  failures; they do not estimate accuracy on real mail.
- The checks cannot judge tone, helpfulness or subtle factual errors. Read the
  replies in the results file before quoting a result.
- The semantic validator inside the pipeline uses the same model that wrote
  the reply, so a pass there is not independent confirmation.
- A partial run (`--max-cases`, or one stopped by the spending cap) never
  reports a gate result.

## 5. Recorded results

Fill this in from the two report files after a real run. Do not publish a
number that was not produced by a completed run.

| Date (UTC) | Model | Stage | Cases | Key results | Gates | Cost |
|---|---|---|---|---|---|---|
| _pending_ | | Triage | | coverage, priority macro-F1, reply F1, deadline exact | | |
| _pending_ | | Reply drafting | | completion, request recall, status accuracy, forbidden text, over-extraction | | |
