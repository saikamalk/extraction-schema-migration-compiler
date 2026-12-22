# Changelog

Simple-English record of what changed in each version.

## 1.2.0 — 2026-12-23

- Evidence from a file is no longer held all in memory.
  It is streamed into a temporary SQLite index on disk
  (Python's built-in `sqlite3`, no new dependency),
  looked up by evidence ID or record ID as needed,
  and deleted when the run ends.
  The old demo-scale in-memory evidence limit no longer gates runs.
  Small in-memory evidence (demo, tests, benchmark) still works.
- Duplicate evidence IDs are now a clear error naming the line.
  Before, the last piece silently replaced the earlier one.
  A record naming a missing evidence ID still skips that piece,
  so answers stay blank instead of being guessed.
- Resume now also refuses if the evidence file changed
  since the checkpoint was written.
- Nested lists: `items: list[Item]` is migrated item by item.
  Template paths (`items[].discount`) in schemas and plans expand to
  concrete paths (`items[id=a].discount`) matched by the key declared
  in the plan's `list_migrations`. Unchanged item boxes stay locked,
  new item boxes are filled per item, output order is stable, added
  items are abstain-by-default or `extract_all` whole new items, and
  removed items need destructive acknowledgement.
- Cross-field checks: plans may declare `cross_checks` from a fixed
  rule registry (`equals_locked`, `not_equals_locked`,
  `implies_blank`, `range_consistent`, `consistent_with`) with
  error/warning severity. Errors dead-letter after the merge;
  warnings pass with a provenance note counted in the report.
  Checks and list policies are covered by the approval fingerprint.
- Terminal demo GIF at the top of the README, rendered from real
  captured command output.
- Optional observability hooks (`on_extraction` / `on_record` /
  `on_finish`, ids and counts only, never values or text) with a
  Langfuse/OpenTelemetry example. Core gains no new dependency.
- Interview answers doc: simple-English Q&A for the hard questions.
- Discriminated unions remain unsupported, now with a clearer reason
  and a documented roadmap. See docs/nested-and-cross-field.md.

## 1.1.0 — 2026-12-22

Renamed to **FieldLock** — Lock correct fields. Fill only what's new.
Formerly Extraction Schema Migration Compiler. Old GitHub links
redirect, the old `extract-migrate` command and `extract_migrate`
imports still work.

- One-command wizard: `fieldlock run` checks your files, shows the
  plan in plain English, asks for approval, migrates, verifies, and
  prints a simple report. Same safety gates as the five step-by-step
  commands, in one flow.
- Python API: `from fieldlock import migrate` — one function for
  developers, with a required named approver.
- Sample input files in `examples/sample-input/` you can copy and edit.
- README and docs rewritten simple-first: what you give, what you
  get, and how this reduces code change when the form changes.
- Date boxes carry an exact ISO format rule (`YYYY-MM-DD`) in the
  field specs, and clear date answers in other formats are rewritten
  to ISO before merging. Ambiguous dates are never guessed.
  Messy-document retest: partial 420/420 gold boxes vs 398/420 for
  full re-extraction (see the benchmark report).

## 1.0.0 — 2026-12-22

First public release.

What it does:

- Compares the old form design (Pydantic schema v1) with the new one (v2).
- Writes a simple migration plan. A human must approve the plan before
  anything runs. Editing the plan after approval cancels the approval.
- Locks correct old answers. The AI model is never asked about them,
  so they cannot change.
- Fills only the new boxes, from the original document text.
  Every new answer must show proof, or the box stays blank. Never guess.
- Works offline with a fake extractor for tests and the demo.
  Real runs can use OpenAI or Azure OpenAI, with a hard call cap
  so spending cannot run away.
- Large runs can work in parallel (`--concurrency`), retry safely when
  the model provider is busy, and pause and resume
  (`--checkpoint` / `--resume`) without paying twice for finished records.
- Includes a GraphRAG example, a 60-record benchmark, and measured
  real-model results with honest limits in
  [docs/real-model-benchmark.md](https://github.com/saikamalk/fieldlock/blob/main/docs/real-model-benchmark.md).

Honest limits:

- Input is text. PDF or image files must be turned into text first
  (PDF reader or OCR). That step is not part of this tool.
- Benchmark records are made up (synthetic), one model, single runs.
  Results show this test, not a general promise.
- No dashboard, no live database adapters yet.
