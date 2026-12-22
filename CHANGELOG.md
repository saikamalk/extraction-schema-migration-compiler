# Changelog

Simple-English record of what changed in each version.

## Unreleased

- Date boxes now carry an exact ISO format rule (`YYYY-MM-DD`) in
  the field specs, and clear date answers in other formats are
  rewritten to ISO before merging. Ambiguous dates are never
  guessed. Messy-document retest: partial 420/420 gold boxes vs
  398/420 for full re-extraction (see the benchmark report).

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
  [docs/real-model-benchmark.md](https://github.com/saikamalk/extraction-schema-migration-compiler/blob/main/docs/real-model-benchmark.md).

Honest limits:

- Input is text. PDF or image files must be turned into text first
  (PDF reader or OCR). That step is not part of this tool.
- Benchmark records are made up (synthetic), one model, single runs.
  Results show this test, not a general promise.
- No dashboard, no live database adapters yet.
