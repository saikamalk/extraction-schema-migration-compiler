# How FieldLock works, step by step

Simple words first. Technical words are explained when they first appear.

## The idea in one line

**Lock correct fields. Fill only what's new.**

Most users run one command — `fieldlock run` — and FieldLock does
the steps below in order, pausing for human approval. The
step-by-step commands exist for full control; the safety gates are
the same either way.

## Step 1: Compare the old form and the new form

A form design is called a **schema**.
One box on the form is called a **field**.

The tool lists every box on the old form and every box on the new form.
Then it sorts each change into one group:

| Group | Simple meaning | Example |
|---|---|---|
| Locked | Same box, do not touch | Company name stays company name |
| Simple copy rule | A safe rule can do it, no AI needed | Box renamed from `title` to `job_title` |
| Default value | Fill with an approved fixed value | New box `status`, default `"active"` |
| Fill from document | Ask the extractor, using the original paper | New box `founded_in_city` |
| Ask a human | The change is unclear; a person must decide | One box splits into city and country |
| Removed | The box is gone; a human must approve removal | Old box `fax_number` |
| Not supported | The tool cannot do this safely yet | A box that can be many types at once |

When the tool is unsure, it asks a human.
It never guesses.

Rename ideas are only suggestions for the human.
They are never applied automatically.

## Step 2: Make a plan

The plan is a YAML file.
A human can read it, edit it, and discuss it.

The plan says, for every box:

- what to do: keep, copy, fill, remove, or ask
- which simple copy rule to use, if any
- safety limits, like the maximum number of records
- evidence rules, like "every answer must cite proof"

Plan files can only name copy rules from a fixed list.
They can never run free code.

## Step 3: A human approves the plan

Nothing runs before approval.

Approval is tied to the exact plan content with a fingerprint.
A fingerprint is a short hash: a code that changes if the content changes.

If anyone edits the plan after approval, the fingerprint changes.
The old approval no longer counts.
A human must approve the new plan again.

## Step 4: Copy first, with simple rules

Simple copy rules are called **deterministic transforms**.
Deterministic means: same input, same output, every time. No AI.

Examples:

- Copy a renamed box to its new name.
- Change the number `5` to `5.0` when the new form wants decimals.
- Map an old label to a new label, using an approved table.
  For example: `"earnings call"` becomes `"earnings_call"`.
- Fill a box with an approved constant value.
- Remove a box, only if a human approved the removal.

## Step 5: Fill only the new boxes

Only new or changed boxes go to the **extractor**.
An extractor fills boxes by reading evidence.
Evidence means pieces of the original document.

Rules for the extractor:

- It only receives the new boxes. It never sees locked boxes as targets.
- Every answer must cite the evidence it came from.
- If there is no proof, it must leave the box blank.
  Leaving blank on purpose is called **abstention**.
- Answers that do not fit the new form's rules are rejected.
- Answers for boxes it was not asked about are rejected.

For offline tests and the demo, a **fake extractor** returns fixed
answers from a fixture file. For real runs, OpenAI and Azure OpenAI
adapters plug in through the same shape.
Measured quality and cost from one real run:
[real-model-benchmark.md](real-model-benchmark.md).

## Step 6: Merge, and protect locked boxes

New answers are merged into the record.
Locked boxes are then checked value by value.

Locked means: the value after migration must be exactly the value before.
This also covers renamed boxes: the new box must hold the old box's value.

If any locked value changed, the record fails safely.
It goes to a failure file, called the dead-letter file.
It is never silently written with a wrong value.

The full new record must also pass the new form's rules.
Only then is it written.

Lists of items work the same way, item by item. A plan declares the
item key, like `id`. Existing item boxes stay locked, new item boxes
are filled per item (`items[id=a].discount`), and answers are matched
by key, never by position. Added items are taken only when the plan
opts in; removed items only with destructive approval.

A plan may also declare **cross-field checks**: rules that two boxes
must agree, like a new `risk_tier` matching the locked `score`.
An error check sends the record to the dead-letter file. A warning
check lets it pass with a proof note, counted in the report.
Detail: [nested-and-cross-field.md](nested-and-cross-field.md).

## Step 7: A note for every change

Every changed box gets a **provenance** note.
Provenance means: a small note saying where the value came from.

The note records:

- which record and which box
- what action was taken
- a hash of the old value and the new value
- which evidence was cited, if any
- whether the box was left blank, and why

Notes never contain the raw document text.

## Step 8: Write files safely

Records are read one line at a time.
This is called streaming. It keeps memory use low for records.

Evidence is streamed the same way into a temporary index file
on disk (SQLite, built into Python).
Only the pieces a record needs are read back.
So a big evidence file does not have to fit in memory.
The index needs free disk space about the size of the evidence file.
It is deleted when the run ends, even if the run fails.

Outputs are written to temporary files first.
Each temporary file is checked by line count and hash.
Then files are moved into their final place.

A manifest file is written **last**.
The manifest means: this run is complete.
Outputs without a complete manifest should be treated as incomplete.

Old outputs are never overwritten silently.
To overwrite, you must ask explicitly and give a backup folder.

## Big runs: parallel work and pause-and-resume

By default, records are done one by one.

`--concurrency 4` works on 4 records at the same time.
Output order still matches input order exactly.
Call caps stay hard: retries count against the cap, and
rate-limit answers (HTTP 429) wait with growing delays before retrying.

`--checkpoint progress.jsonl` writes one line per finished record.
If the run stops, run again with the same checkpoint and `--resume`.
Finished records are not sent to the model again.
Resume refuses if the plan, the input file, or the evidence file
changed since the checkpoint was written,
so two different runs can never mix.
The evidence index is rebuilt from the evidence file on resume.

## Step 9: Verify

The verify command re-reads the outputs and checks:

- locked values did not change
- new records fit the new form
- the manifest says the run completed

It reports problems. It does not fix them.

## What this tool does not promise

- Locked means "not changed by this tool".
  It does not prove the old value was correct.
- A cited answer is not guaranteed true.
  Citations show where the answer claims to come from.
- The demo checks a small made-up example.
  It does not inspect a live graph database or search index.
- The benchmark counts requested boxes offline.
  It does not prove money saved, speed, or AI quality.
