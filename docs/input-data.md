# What you give FieldLock, and what you get back

FieldLock needs 4 things. Copyable sample files are in
`examples/sample-input/`. The one-command wizard checks every file
and explains problems in simple English before anything runs:

```bash
fieldlock run
```

## 1. Old form design

The boxes the old form had.
In code, this is a Pydantic model.

Example boxes: company name, person name, job title.

## 2. New form design

The boxes the new form needs.
Also a Pydantic model.

Example boxes: company name, person name, job title,
**founded in which city**, **working since when**.

You tell the tool where the models live, like this:

```bash
fieldlock run --v1 myapp.schemas:RecordV1 --v2 myapp.schemas:RecordV2 \
  --records records.jsonl --evidence evidence.jsonl \
  --approved-by your-name --yes
```

> Warning: loading a form design runs trusted local Python code.
> Only load code you trust.

## 3. Old filled records

The answers already filled using the old form.
One record per line, in a JSONL file.
JSONL means: one JSON object per line.

```json
{"record_id": "rec-001", "schema_version": "RecordV1", "data": {"company": "Northstar Robotics", "person": "Mira Rao", "job_title": "CTO"}, "evidence_ids": ["ev-001"]}
```

Each record needs:

- `record_id` — a stable ID for the record
- `data` — the filled boxes, using the old form
- `evidence_ids` — which document pieces this record came from

## 4. Original documents, as text

The papers the answers came from.
We call pieces of these papers **evidence**.
One evidence piece per line, also JSONL.

```json
{"evidence_id": "ev-001", "record_id": "rec-001", "document_id": "call-notes-1", "text": "Mira Rao joined Northstar Robotics in 2021. Northstar was founded in Pune.", "source_hash": "sha256:..."}
```

Each evidence piece needs:

- `evidence_id` — a stable ID
- `text` — the document text
- `source_hash` — a hash of the source, so changes can be detected

From this evidence, the new boxes can be filled:
founded city = Pune, working since = 2021.

Each `evidence_id` must be unique.
If two pieces use the same ID, the tool stops with a clear error
instead of silently using one of them.
If a record names an evidence ID that is not in the file,
that piece is skipped and the box can stay blank.

A big evidence file is fine:
the tool streams it into a temporary index on disk
and reads back only the pieces each record needs.
The index is deleted when the run ends.

If the evidence does not say something, the box stays blank.
The tool never guesses.

## Do you need images?

No. This tool needs text.

If your documents are scanned images or PDFs, another tool must
first turn them into text. That step is called **OCR**.

Simple flow:

```text
Image or PDF -> OCR makes text -> this tool fills only the new boxes
```

This tool does not do OCR.

## What if the original documents are lost?

Then new boxes cannot be filled from proof.
The tool can still:

- compare the old and new forms
- copy renamed boxes
- apply simple copy rules and default values

But it will not invent answers for new boxes.
They stay blank, or a human must supply another source.

## What you get back

One output folder. Each file has a job:

| File | What is in it |
|---|---|
| `migrated.jsonl` | Records in the new form — load into your database, search, or graph |
| `dead-letter.jsonl` | Records that failed safely, with the reason — fix only these |
| `provenance.jsonl` | Proof note per new answer: which document piece it came from |
| `plan.yaml` + manifest | The approved plan, and the "run complete" marker with counts and tokens |

Provenance notes contain hashes and evidence IDs.
They never contain raw document text.
