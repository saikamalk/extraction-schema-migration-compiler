# Input data: the 4 things this tool needs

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
extract-migrate diff --v1 myapp.schemas:RecordV1 --v2 myapp.schemas:RecordV2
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

## Output data

A migration run writes three files, plus a manifest:

| File | What is in it |
|---|---|
| Migrated records | Records in the new form |
| Dead-letter file | Records that failed safely, with the reason |
| Provenance file | One note per changed box: where the value came from |
| Manifest | Written last; means the run is complete |

Provenance notes contain hashes and evidence IDs.
They never contain raw document text.
