# Real-model benchmark: partial vs full re-extraction

Simple question: when the form changes, is it better to fill only the
new boxes, or ask the AI to fill every box again?

We ran both ways on the same 60 made-up records, with the same real
model, the same evidence, and the same correct answers (gold labels).
40 records are development records. 20 are held out and frozen.

- Model deployment: `gpt-4.1-mini-1` (Azure OpenAI, Global Standard)
- Hard cap: 200 provider call attempts across both ways
- Raw numbers: `examples/benchmark/real-results.json`
- Runner: `scripts/real_benchmark.py`

## Results

| Measure | Partial (our tool) | Full re-extraction |
| --- | ---: | ---: |
| Records | 60 | 60 |
| Migrated OK | 60 | 0 |
| Dead-lettered | 0 | 60 |
| Provider calls (successful) | 60 | 60 |
| Call attempts incl. retries | 94 | 75 |
| Boxes requested from model | 180 | 780 |
| Input tokens | 15,180 | 17,940 |
| Output tokens | 7,573 | 30,103 |
| Total tokens | 22,753 | 48,043 |
| Estimated cost (USD) | $0.018 | $0.055 |
| Wall time | 297 s | 366 s |
| Locked-box violations | 0 | 209 |
| Gold accuracy (420 boxes) | 420/420 = 100% | 180/420 = 42.9% |
| Wrong values | 0 | 0 |
| Blank where answer exists | 0 | 240 |

Gold accuracy by split:

| Split | Partial | Full |
| --- | ---: | ---: |
| Development (40 records, 280 boxes) | 280/280 | 120/280 |
| Held out (20 records, 140 boxes) | 140/140 | 60/140 |

Every non-blank model value carried a citation to supplied evidence
(partial: 120 cited values; full: 244). Fake citations and extra
boxes are rejected by the envelope check before merging, so citation
validity is enforced by construction, not just observed.

## Why full re-extraction failed

Full mode asks the model for all 13 boxes using only the evidence
text. The evidence does not contain locked facts like company name,
person name, job title, or score. The model correctly left those
blank instead of guessing, so every record failed new-form
validation (required name boxes were empty), and 209 locked values
differed from the old record. Its 180 "correct" gold boxes are the
boxes whose correct answer is blank. It produced zero wrong values:
the failure is missing data, not hallucination.

Partial mode never asks the model for locked or rule-based boxes.
It copies locked values, applies simple rules (label mapping, number
widening), and asks the model only for the 3 new semantic boxes.
All 60 records migrated, with 0 locked violations and every gold
box correct, including correct blanks where evidence was absent or
conflicting.

## Cost basis

Tokens are the provider-reported usage counts. Dollar figures are
list-price estimates: Azure GPT-4.1-mini Global at $0.40 per 1M
input tokens and $1.60 per 1M output tokens
(https://azure.microsoft.com/pricing/details/azure-openai/).
Cached-input discounts are not applied. Retried attempts that
returned HTTP 429 are counted in call attempts; only successful
calls report tokens.

On this test, partial used 22,753 tokens vs 48,043 for full
(about 53% fewer total tokens) and an estimated $0.018 vs $0.055.
That is a measured result for this dataset and model, not a general
savings guarantee.

## Honest limits

- 60 synthetic records, one model, one run. Small sample.
- Evidence sentences are short and explicit. Real documents are
  messier, so real accuracy will be lower.
- One annotator made the gold labels (project author).
- Full mode is the naive baseline: evidence only, no old record.
  A smarter full re-extraction that also reads the old record would
  score better, at the cost of trusting the model with locked data.
- Wall time includes rate-limit retries (49 retried attempts) and
  sequential calls. It is not a latency benchmark.
- Gold scoring above is on final migrated output. Full mode produced
  no valid final records, so its score reflects blanks. The runner
  now also keeps raw full-mode values for future runs.
