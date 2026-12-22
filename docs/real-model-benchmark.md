# FieldLock measured results: partial vs full re-extraction

Simple question: when the form changes, is it better to fill only the
new boxes (FieldLock, called "partial" below), or ask the AI to fill
every box again ("full re-extraction")?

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

## Phase B: fairer test, complete documents for both ways

The first test had a weakness: full re-extraction got only short
evidence, without locked facts like names and score. A fair critic
would say, "Of course it failed."

So we ran a second test. Both ways got the **same complete original
document** for each record. The only difference is how many boxes
the model was asked to fill: 3 new boxes (partial) or all 13 boxes
(full).

How each document was made, from the same made-up facts, as natural
sentences:

- Company, person, job title, event, event date, acquired company
  (when there is one), and score are stated in plain sentences.
- The original evidence sentence is included. It states the new
  facts (joined date, left date, founding city), or says they are
  absent or conflicting.
- Blank correct answers are never stated as facts. The ambiguous
  headquarters split is not stated, so leaving it blank stays correct.
- No field names, answer format, or allowed label values are leaked.

Same 60 records, same correct answers, same model, hard cap of 200
call attempts. Raw numbers:
`examples/benchmark/real-results-full-doc.json` (documents included).

| Measure | Partial (our tool) | Full re-extraction |
| --- | ---: | ---: |
| Records | 60 | 60 |
| Migrated OK | 60 | 18 |
| Dead-lettered | 0 | 42 |
| Provider calls (successful) | 60 | 60 |
| Call attempts incl. retries | 92 | 73 |
| Boxes requested from model | 180 | 780 |
| Input tokens | 17,840 | 20,600 |
| Output tokens | 7,614 | 30,008 |
| Total tokens | 25,454 | 50,608 |
| Estimated cost (USD) | $0.019 | $0.056 |
| Wall time | 297 s | 367 s |
| Locked-box violations | 0 | 0 |
| Gold accuracy (420 boxes) | 420/420 = 100% | 378/420 = 90.0% |
| Wrong values | 0 | 42 |
| Blank where answer exists | 0 | 0 |
| Correct blanks | 180 | 180 |

Gold accuracy by split:

| Split | Partial | Full |
| --- | ---: | ---: |
| Development (40 records, 280 boxes) | 280/280 | 253/280 |
| Held out (20 records, 140 boxes) | 140/140 | 125/140 |

Every non-blank model value carried a citation to the supplied
document (partial: 120 cited values; full: 560). Total call
attempts were 165 of the 200 cap; retries were rate limits.

### What changed, honestly

Full re-extraction improved a lot with complete documents, as
expected: 0/60 migrated became 18/60, locked-box violations fell
from 209 to 0, and blank-where-answer-exists fell from 240 to 0.
With the full document, the model found the facts.

All 42 remaining full-mode failures are one box: `event_type`.
The model answered with natural labels like "earnings call" and
"leadership change" instead of the new form's exact allowed values
`earnings_call` and `leadership_change`, so those records failed
new-form validation. Partial mode never asks the model for that
box: a simple approved label-mapping rule converts it exactly.

Honest caveat: our extractor prompt gives field names only, not
the allowed label values. A full re-extraction prompt that lists
allowed values could fix this format error. That is exactly the
kind of per-field rule partial mode avoids needing from the model,
but a stronger baseline should be tested before claiming more.

The token gap remained: partial used 25,454 tokens vs 50,608 for
full, about 50% fewer on this test. Input tokens were close
(17,840 vs 20,600) because both ways read the same document. The
gap is output: 7,614 vs 30,008, because full writes every box
again. Estimated cost was $0.019 vs $0.056 at the list prices
above. Measured result for this setup, not a general guarantee.

## Test 3: strongest baseline — schema-aware prompt, complete documents

The honest caveat above said a smarter full prompt might fix the
42 format failures. So we tested exactly that.

Same 60 records, same complete documents, same model. One change:
both prompts now include **field specs** — each box's exact allowed
values, type, and description, taken from the target form. For
example, `event_type` must be exactly one of `earnings_call`,
`acquisition`, `leadership_change`. Partial got specs for its
3 requested boxes; full got specs for all 13 boxes. Field specs are
now a built-in feature of the tool, not just this test.

Raw numbers: `examples/benchmark/real-results-schema-aware.json`.
Total call attempts: 170 of the 200 cap; retries were rate limits.

| Measure | Partial (our tool) | Full re-extraction |
| --- | ---: | ---: |
| Migrated OK | 60/60 | 60/60 |
| Boxes requested | 180 | 780 |
| Input tokens | 23,360 | 33,800 |
| Output tokens | 7,425 | 29,764 |
| Total tokens | 30,785 | 63,564 |
| Estimated cost | $0.021 | $0.061 |
| Wall time | 296 s | 364 s |
| Locked-box violations | 0 | 0 |
| Gold accuracy (420 boxes) | 420/420 = 100% | 420/420 = 100% |
| Wrong values | 0 | 0 |
| Correct blanks | 180 | 180 |

Gold accuracy by split: both modes 280/280 development and
140/140 held out. Every non-blank value cited the supplied
document (partial: 144 cited values; full: 587).

### What this means, honestly

The stronger baseline worked: full re-extraction's 42 format
failures disappeared, and on these clean synthetic documents both
ways reached 100% gold accuracy. The quality gap from Test 2 was a
prompt-format gap, not proof that full re-extraction cannot work.

What gap remains is cost and safety shape, not accuracy here:

- Partial used about **52% fewer total tokens** (30,785 vs 63,564)
  and about one-third the estimated cost ($0.021 vs $0.061),
  because it writes only the new boxes. Field specs raised input
  tokens for both modes versus Test 2; that is the price of
  preventing format mistakes.
- Locked boxes in partial mode **cannot** change, by construction
  and by check. In full mode they happened not to change on this
  clean test; nothing structural prevents it on messier documents.
- Deterministic rules (label mapping, number widening) still need
  no model call, no prompt rules, and cannot drift between runs.

So the honest claim is now: **same measured quality on this clean
synthetic test, about half the tokens, with locked values protected
by construction.** Not a general savings or quality guarantee.

## Test 4: messy documents, strongest baseline for both ways

Clean documents are not real life. So we ran a fourth test with the
same 60 records, same correct answers, same model, and field specs
for both ways — but each complete document was rewritten like a
messy internal note:

- Typos in non-critical words ("recieved", "seperate", "managment")
- Irrelevant office chatter with unrelated numbers and dates
  (picnic dates, parking permits, charity totals)
- Facts split across paragraphs, in shuffled order
- Dates in mixed formats: `2018-01-15`, `15 January 2018`,
  `Jan. 15, 2018`, `2018/01/15`
- Score written as "42 pts" and "42.0"; abbreviations like dept.
  and approx.; CEO also spelled out as "chief executive (CEO)"
- One fact repeated with the same value, one clearly unrelated
  distractor company and person, inconsistent capitalisation

The correct answers did not change. No contradicting value for any
correct-answer box was introduced, and blank correct answers were
never stated. Documents are generated with a fixed seed and saved in
`examples/benchmark/real-results-messy.json`. Total call attempts:
167 of the 200 cap; retries were rate limits.

| Measure | Partial (our tool) | Full re-extraction |
| --- | ---: | ---: |
| Migrated OK | 60/60 | 60/60 |
| Boxes requested | 180 | 780 |
| Input tokens | 31,695 | 42,135 |
| Output tokens | 7,511 | 30,102 |
| Total tokens | 39,206 | 72,237 |
| Estimated cost | $0.025 | $0.065 |
| Wall time | 294 s | 364 s |
| Locked-box violations | 0 | 56 |
| Gold accuracy (420 boxes) | 369/420 = 87.9% | 371/420 = 88.3% |
| Wrong values | 51 | 49 |
| Blank where answer exists | 0 | 0 |
| Correct blanks | 180/180 | 158/180 |

Gold accuracy by split: partial 247/280 development and 122/140
held out; full 251/280 and 120/140. Every non-blank value cited
the supplied document (partial: 144 cited values; full: 609).

### What the errors actually were

Exact-match accuracy fell for both ways, from 100% on clean
documents to about 88%. Looking at the wrong values matters more
than the headline:

- **All 51 partial errors are date format, not wrong dates.** The
  model echoed the document's format ("Jan. 15, 2018",
  "2023/02/20") instead of the exact `2018-01-15` form. Every one
  is the correct calendar date. Our field specs say dates are
  "text" without naming the exact format — a real schema should
  specify ISO format, and this test shows why.
- **Full made 27 of the same date-format errors**, and 22 errors
  of a different kind: it guessed `headquarters_city` from the
  founding city, where the correct answer is blank. Partial never
  asks the model for that box (the split is ambiguous, so the
  approved plan abstains), so it kept all 180 correct blanks.
- **Full changed 56 locked values** versus the old record: 25
  event dates in a different format, 30 roles written as
  "chief executive (CEO)" instead of "CEO", and 1 title the same
  way. Semantically the same facts, but not the exact validated
  values. Partial changed 0, by construction and by check.

So on messy documents the honest claim is: **about equal
exact-match accuracy (87.9% vs 88.3%, a 2-box difference), about
46% fewer tokens and about 38% of the estimated cost for partial,
zero locked values changed, and zero guessed blanks — while full
guessed a blank box 22 times.** The biggest fixable weakness this
test found is ours too: date boxes need an exact format rule in
the field specs. Synthetic mess, one model, one run; real
documents also contain contradictions, which this test deliberately
did not add, so real accuracy will be lower still.


## Test 5: messy documents again, after the date-format fix

Test 4 found our own weakness: date boxes had no exact format rule,
so the model echoed the document's format ("Jan. 15, 2018") instead
of `2018-01-15`. We fixed it in two layers, for every date-like box
(by type, name, or description), not just this benchmark:

1. Field specs now say: ISO date exactly as `YYYY-MM-DD` (for
   example `2018-01-15`); convert any date format in the document
   to this format.
2. Extraction validation rewrites clear date answers ("15 January
   2018", "Jan. 15, 2018", "2018/01/15") to `YYYY-MM-DD` before
   merging. Ambiguous dates like `01/02/2018` are never guessed;
   they stay exactly as returned.

Then we re-ran the identical messy test: same 60 records, same
messy documents, same correct answers, same model, field specs and
the same validation for both ways. Raw numbers:
`examples/benchmark/real-results-messy-v2.json`. Total call
attempts: 170 of the 200 cap; retries were rate limits.

| Measure | Partial before → after | Full before → after |
| --- | ---: | ---: |
| Migrated OK | 60/60 → 60/60 | 60/60 → 60/60 |
| Gold accuracy (420 boxes) | 369/420 → **420/420** | 371/420 → 398/420 |
| Wrong values | 51 → **0** | 49 → 22 |
| Correct blanks | 180/180 → 180/180 | 158/180 → 158/180 |
| Locked-box violations | 0 → 0 | 56 → 34 |
| Total tokens | 39,206 → 42,818 | 72,237 → 77,472 |
| Estimated cost | $0.025 → $0.026 | $0.065 → $0.067 |
| Wall time | 294 s → 299 s | 364 s → 366 s |

Gold accuracy by split after the fix: partial 280/280 development
and 140/140 held out; full 266/280 and 132/140.

What changed, honestly:

- **Every date-format error disappeared in both ways.** Partial went
  from 51 wrong to 0. Full's 27 date errors also went away, because
  full received the same specs and validation.
- **Full's remaining 22 errors are the guessed blank box**: it
  still inferred `headquarters_city` from the founding city. The
  date fix cannot help there; partial avoids it by never asking.
- **Full still changed 34 locked values** (down from 56, because
  locked event dates now come back in ISO format). The rest are
  wording changes like "chief executive (CEO)" instead of "CEO".
  Partial changed 0, by construction.
- **Tokens rose a little for both ways** (about 9% partial, 7%
  full) because the date instruction makes each prompt longer.
  Partial still used about 45% fewer tokens than full.

So the updated honest claim is: **on these synthetic messy
documents, partial scored 420/420 vs 398/420, with about 45% fewer
tokens, zero locked values changed, and zero guessed blanks.**
One model, one retest run, synthetic mess with no contradicting
facts; real documents will still be harder.


## Honest limits

- 60 synthetic records, one model, one run. Small sample.
- Evidence sentences are short and explicit. Real documents are
  messier, so real accuracy will be lower.
- One annotator made the gold labels (project author).
- Phase B documents were generated from the same clean facts, in
  short explicit sentences. Real documents are messier, longer, and
  sometimes contradictory, so real accuracy will be lower for both.
- Test 3 gave both modes field specs and complete documents, and
  both reached 100% on this clean synthetic set.
- Tests 4–5 used synthetic messy documents (typos, chatter,
  shuffled facts, mixed date formats, a distractor) with no
  contradicting facts. After the date-format fix, exact-match
  accuracy was 420/420 partial vs 398/420 full; full guessed a
  blank headquarters city 22 times. Real documents also
  contradict themselves, so real accuracy will be lower for both.
- Wall time includes rate-limit retries and
  sequential calls. It is not a latency benchmark.
- Gold scoring above is on final migrated output. Full mode produced
  no valid final records, so its score reflects blanks. The runner
  now also keeps raw full-mode values for future runs.
