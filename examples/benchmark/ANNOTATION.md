Synthetic benchmark annotation rules (single annotator: project author; disclosed limitation)
- All companies, people, locations and dates are fictional and generated deterministically (seed 17).
- Gold v2 values are authored from the generated source evidence text, never from model output.
- works_for.since / works_for.until / founded_in_location are labelled only when the evidence
  sentence explicitly states them; otherwise the gold label is abstention (null).
- headquarters_city / headquarters_country gold is always abstention: the free-text split is
  ambiguous and must not be guessed without an approved parsing rule.
- event_type gold uses the exact enum_map in the plan; unknown labels are dead letters.
- 60 records total: 40 development/demo + 20 held-out. The held-out split is frozen and must
  not be used for prompt or fixture tuning.
- Offline FakeExtractor results measure workflow behaviour only (request counts, locking,
  validation, abstention plumbing, reproducibility). They are NOT semantic-quality, token,
  latency, cost, or savings measurements.
