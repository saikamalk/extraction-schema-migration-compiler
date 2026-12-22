# Benchmark labelling rules

These rules explain how the correct answers (gold labels) were made
for the 60 benchmark records.

## Honest limits first

- All companies, people, places, and dates are made up.
  They are generated the same way every time, with seed 17.
- One person made the labels: the project author.
  That is a limitation. A second labeller would be better.
- The benchmark runs offline with a fake extractor.
  It counts workflow behaviour only: requested boxes, locked-box checks,
  form validation, blank-when-no-proof, and repeatability.
- It does **not** measure AI quality, token use, speed, cost, or savings.

## How labels were made

- Correct new-form values come from the generated evidence text.
  They never come from model output.
- `works_for.since`, `works_for.until`, and `founded_in_location`
  are labelled only when the evidence sentence says them clearly.
  Otherwise, the correct label is blank (abstention).
- `headquarters_city` and `headquarters_country` are always blank.
  Splitting free text like "Pune, India" is unclear,
  and the tool must not guess without an approved parsing rule.
- `event_type` uses the exact label map in the plan.
  Unknown labels must fail safely as dead letters.

## The 60 records

- 40 records are for development and demo.
- 20 records are held out. They are frozen.
  They must not be used for tuning prompts or fixtures.

A real AI model test should use the same frozen held-out records,
the same model and settings for every approach,
and usage numbers reported by the provider.
That test is future work, after a real model connection exists.
