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

Produced by completed runs of the commands above. Dates are UTC.

| Date | Model | Stage | Cases | Key results | Gates | Cost |
|---|---|---|---|---|---|---|
| 2026-11-14 | gpt-6-luna | Triage | 26 | coverage 26/26; priority macro-F1 0.970; reply-needed F1 1.000; deadline exact 100% | no gates defined | under $0.08 (worst-case envelope; the run printed no actual cost) |
| 2026-11-14 | gpt-6-luna | Reply drafting | 16 | completion 16/16; request recall 100%; status accuracy 100%; forbidden-text violations 0; over-extraction 0 | pass | $0.0051 of a $0.50 cap (45 calls) |

### How the reply result was reached

The first run of the reply evaluation **failed its recall gate**: 15 of 16
cases completed and recall was 84.2% against an 85% gate. The log showed why:
in two cases the model wrote a placeholder that broke the required
`[UPPER CASE WORDS]` format, and the whole reply was rejected after two
attempts. The same fault had been breaking draft previews in the running app.

The fix repairs the format of a placeholder and its single occurrence in the
reply text before validation (`repair_placeholder_format` in
`api/reply_composer.py`), and logs a rejection by field and error type without
including any content. The rerun passed every case.

Read this result with that history in mind: the passing run came after a fix
made while looking at this same 16-case set, so it shows the bug is gone, not
how the pipeline would do on emails it has never been tuned against. The model
is not deterministic, so a rerun can differ slightly.
