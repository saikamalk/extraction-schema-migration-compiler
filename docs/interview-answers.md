# FieldLock interview answers, in simple English

Short answers you can say out loud, with the honest detail under each
one. Simple words first: a *form* is a schema, a *box* is a field,
*locked* means "do not touch", and *partial* means "fill only the new
boxes".

## What does FieldLock do, in one line?

> "When an AI extraction form changes, FieldLock locks the correct
> old answers, copies renamed boxes by safe rules, and asks the AI to
> fill only the new boxes from the original document. Every new
> answer must cite proof, or it stays blank."

A human reads and approves the plan in plain English before anything
runs. Editing the plan after approval cancels the approval.

## Partial vs full re-extraction: why not just redo everything?

> "Full re-extraction asks the model to fill every box again. That
> costs more tokens, and correct answers can change between runs —
> a validated `CEO` can come back as `chief executive (CEO)`. Partial
> never asks about locked boxes, so they cannot change. That is
> safety by construction, not safety by hoping the model behaves."

Full re-extraction is simpler to write once, and if you have no old
records worth protecting, or the original documents are gone, it may
be the right choice. FieldLock is for when old answers were already
checked and must not drift. Measured numbers are below — including
the test where a strong full baseline matched partial on quality.

## How does it reduce code change?

> "Without it, every form change touches four places: the extraction
> prompt, a one-time migration script, a full re-extraction run, and
> hand-written safety checks. With FieldLock, the developer edits the
> Pydantic model and approves a generated plan. Prompt building, copy
> rules, locked checks, citations, and verification are the library's
> job, reused on every change."

So the code change per form change becomes: **edit the model, read
the plan, approve it.** The plan is also the audit record: anyone can
see exactly what was approved, and its fingerprint binds the approval
to that exact content.

## Evidence lookup: does that scale?

> "File evidence is streamed into a temporary SQLite index on disk
> — Python's built-in sqlite3, no new dependency — and fetched
> piece by piece by evidence ID or record ID, so evidence memory
> stays flat as the corpus grows. The index needs free disk about
> the size of the evidence file and is deleted when the run ends.
> Lookups are thread-safe for parallel runs, and resume refuses if
> the evidence file changed since the checkpoint."

Records are streamed line by line, output order is deterministic
even with `--concurrency`, and `--checkpoint` / `--resume` means a
stopped run does not pay the model again for finished records.
Honest remaining limit: records and results are still collected in
memory during a run, so very large record sets are the next scaling
step, named as such in the README.

## What about cross-field semantic drift?

Example: the form splits `headquarters` into `headquarters_city` and
`headquarters_country`, or a new `working_since` must agree with a
locked `job_title` and dates already on the record. Filling each new
box alone can produce answers that are individually plausible but
together wrong — for example guessing the headquarters city from the
founding city, which is exactly the mistake full re-extraction made
22 times in our messy test.

> "Three layers handle this. First, ambiguous splits are not filled
> by the AI at all: the plan asks a human, and the approved decision
> can be 'leave blank'. Second, every new value must cite evidence
> or stay blank, so the model cannot invent a consistent-looking
> story. Third, cross-check rules that compare new values against
> locked fields and each other (a fixed rule registry in the
> approved plan, no free code — for example new `risk_tier` must
> agree with locked `score` ranges), so a contradiction
> dead-letters the record for a human, or warns with a provenance
> note, instead of passing silently."

The checks are only as good as the rules a human declares in the
plan: an undeclared contradiction can still pass. That is a stated
limit, not a solved problem. See
[nested-and-cross-field.md](nested-and-cross-field.md).

## Nested models, lists, and unions: what works?

> "Nested models work: the diff walks into them and classifies leaf
> boxes by path, like `works_for.since`. Lists of items work item by
> item: the plan declares a key box like `id`, old items are matched
> to new items by that key, unchanged item boxes stay locked, new
> item boxes are filled per item, and output order is stable even
> if answers come back reordered. Added items are abstain-by-default
> or extracted whole only when the plan opts in; removed items need
> explicit destructive acknowledgement. Optional fields
> (`str | None`) work. Multi-branch unions — including discriminated
> unions — recursive models, and sets are reported as unsupported
> instead of being migrated silently, with a documented roadmap:
> variant paths like `pets[kind=cat].meows`, matched by key plus
> discriminator, and a discriminator change is a human decision."

The design rule: when the tool cannot prove a change is safe, it
says so and asks a human. Unsupported shapes block the run with a
clear reason; they are never coerced quietly.

## How is it distributed? Is it on PyPI?

> "It is a Python package, `fieldlock`, MIT licensed, on GitHub with
> releases and CI on Python 3.11 and 3.12. The PyPI name is reserved
> in the project metadata and the upload is pending, so today you
> install from the GitHub release wheel or from source. Runtime
> dependencies are only Pydantic 2 and PyYAML. The old name,
> Extraction Schema Migration Compiler, still works: old links
> redirect and the `extract-migrate` command is kept as an alias."

Do not claim `pip install fieldlock` works until the PyPI upload is
actually done. The README says the same.

## What are the honest limits?

- **Not first or unique.** Similar tools exist (Pydantic model
  versioning, JSON Schema changelogs, GraphRAG ontology evolution).
  The aim is the full safe workflow in one place, not novelty.
- **Locked means unchanged, not correct.** If the old value was
  wrong, FieldLock faithfully keeps the wrong value.
- **Text in, text out.** PDFs and scanned images need a PDF reader
  or OCR first. If the original documents are lost, new boxes cannot
  be filled; only comparison and copy rules remain.
- **Evidence is indexed on disk** (temporary SQLite, deleted at
  run end); records/results are still collected in memory.
- **Some form shapes are unsupported** — multi-branch and
  discriminated unions, recursive models, sets. List items need a
  stable key box for per-item AI filling.
- **No live database adapters yet** (no Neo4j or Azure AI Search
  connection), no dashboard, no login, no billing. Outputs are files
  you load into your own system.
- **A human must approve.** That is a feature for safety and a cost
  for automation; there is no silent auto-approve path.
- **Loading a form design runs trusted local Python code.** Only
  load code you trust. Plan files can name copy rules but can never
  run free code, and YAML is read with the safe loader only.

## Measured results — and their caveats

60 made-up records, Azure GPT-4.1-mini, partial (FieldLock) vs full
re-extraction, same documents and same correct answers (gold
labels). Full report: [real-model-benchmark.md](real-model-benchmark.md).

- **Messy documents, latest test** (typos, chatter, shuffled facts,
  mixed date formats, a distractor; both ways got complete documents
  and exact field specs): partial **420/420** gold boxes correct vs
  **398/420** for full; **42,818 tokens vs 77,472**; locked values
  changed **0 vs 34**; guessed blank boxes **0 vs 22**.
- **Clean documents, strongest baseline:** both ways 60/60 migrated
  and 420/420 correct. Partial used 30,785 tokens vs 63,564 — about
  half — with locked values protected by construction. So on clean
  data the honest claim is cost and safety shape, not accuracy.
- **Earlier, weaker baselines** showed larger quality gaps (full
  re-extraction failing on missing facts, then on label formats).
  Those tests are kept in the report with their caveats, because
  hiding them would overstate the result. One of them also found a
  real weakness in FieldLock itself — date boxes needed an exact
  ISO format rule — which was fixed and retested.

Caveats to say out loud: synthetic records, one model, single runs,
one annotator for the gold labels, and no contradicting facts in the
documents. Real documents are messier, so real accuracy will be
lower for both ways. This is evidence for this setup, **not** a
general savings or quality guarantee.

## If they ask "what would you build next?"

> "PyPI release first, then streaming record/result handling for
> very large record sets, discriminated-union support, and a fair
> benchmark on messier, contradicting documents with a second
> annotator, because that is where my current numbers are weakest."
