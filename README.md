# Extraction Schema Migration Compiler

**Change the form. Keep the correct answers. Fill only what is new. Never guess.**

## The story in simple words

A school office has 10,000 student report cards.
Then the report card form changes.
A new box is added. One box gets a new name. One box splits into two.

The bad way: throw away all cards and fill every box again.
That is slow and costly.
Worse, correct marks can change by mistake.

Our way:

- Correct boxes stay **locked**. Locked means: do not touch.
- Renamed boxes are simply copied.
- Only the **new boxes** are filled, by looking at the original paper.
- If the paper does not say the answer, we leave it blank. We never guess.
- A human checks and approves the plan before anything changes.

## The real problem

Companies use AI to read documents and fill a form.
For example: company name, person name, job title.
Later, the form changes. New boxes are added, like "Founded in which city?"

Today, teams often re-read every document and fill every box again.
That costs money, and correct answers can change between runs.

This tool fills only the new boxes.
Old correct answers stay locked.
Every change gets a small note: where did this value come from?

## Words we use

| Simple word | Technical word |
|---|---|
| Form design | Schema |
| One box on the form | Field |
| Reading a document and filling the form | Structured extraction |
| Do not touch | Locked field |
| Original paper | Retained source evidence |
| Leave blank when there is no proof | Abstention |
| Note saying where a value came from | Provenance |

## How it works

1. **Compare** the old form and the new form.
2. **Sort every box** into a group:
   locked, simple copy rule, default value, fill from the document,
   ask a human, removed, or not supported.
3. **Make a plan.** The plan is a YAML file a human can read.
4. **A human approves the plan.** If anyone edits the plan after approval,
   the approval stops being valid.
5. **Copy first.** Simple rules run first. No AI is needed for these.
6. **Fill only new boxes.** The extractor reads the original document,
   fills only the new boxes, and cites the proof.
   No proof means blank.
7. **Check locked boxes.** Locked values must be exactly the same as before.
   If not, the record fails safely. It is never silently changed.
8. **Write safely.** Outputs go to temporary files first.
   They are checked, then moved into place.
   A manifest file is written last. It means: this run is complete.

More detail: [docs/how-it-works.md](https://github.com/saikamalk/extraction-schema-migration-compiler/blob/main/docs/how-it-works.md)

## Input data: 4 things

1. **Old form design** — the boxes the old form had.
2. **New form design** — the boxes the new form needs.
3. **Old filled records** — answers already filled, one record per line.
4. **Original documents** — the papers the answers came from, as text.

Example old record:

```json
{"company": "Northstar Robotics", "person": "Mira Rao", "job_title": "CTO"}
```

Example document line:

> "Mira Rao joined Northstar Robotics in 2021. Northstar was founded in Pune."

So the new boxes can be filled: founded city = Pune, working since = 2021.

No images are needed. If documents are scanned images or PDFs,
another tool must first turn them into text. That step is called OCR.
This tool does not do OCR.

Full guide: [docs/input-data.md](https://github.com/saikamalk/extraction-schema-migration-compiler/blob/main/docs/input-data.md)

## Quick start

No API key is needed. Everything runs offline.

```bash
pip install -e ".[dev]"
extract-migrate demo --offline   # small made-up example
extract-migrate benchmark        # count requested boxes: 180 vs 780
pytest -q                        # run the tests
```

Expected demo result: 3 records migrated, 0 locked boxes changed,
5 of 5 gold questions passed.
One question passes only if the tool leaves a box blank instead of guessing.

## Commands

```bash
# 1. Compare old and new forms
extract-migrate diff --v1 myapp.schemas:RecordV1 --v2 myapp.schemas:RecordV2 --out diff.json

# 2. Make a plan, then check it
extract-migrate plan --diff diff.json --out migration.yaml
extract-migrate validate-plan migration.yaml --v1 myapp.schemas:RecordV1 --v2 myapp.schemas:RecordV2

# 3. A human approves the exact plan
extract-migrate approve-plan migration.yaml --approved-by "your-name"

# 4. Dry run first, then migrate
extract-migrate migrate --plan migration.yaml --v1 myapp.schemas:RecordV1 --v2 myapp.schemas:RecordV2 \
  --input records.jsonl --evidence evidence.jsonl --dry-run
extract-migrate migrate --plan migration.yaml --v1 myapp.schemas:RecordV1 --v2 myapp.schemas:RecordV2 \
  --input records.jsonl --evidence evidence.jsonl \
  --output migrated.jsonl --dead-letter dead-letter.jsonl --provenance provenance.jsonl \
  --fixtures fixtures.json

# 5. Verify the outputs
extract-migrate verify --plan migration.yaml --v2 myapp.schemas:RecordV2 \
  --input records.jsonl --output migrated.jsonl
```

> Warning: loading a form design runs trusted local Python code.
> Only load code you trust.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Finished, but some records failed safely (dead letters) |
| 2 | Form load error, or bad input file |
| 3 | A form shape we do not support yet |
| 4 | Plan is invalid, unclear, old, or not approved |
| 5 | Stopped by an input error or a safety limit |
| 6 | Output problem, or refusing to overwrite old outputs |
| 7 | Verification or benchmark checks failed |

## Project structure

```text
src/extract_migrate/
├── core/          Small shared helpers: hashes, field paths, error types
├── schema/        Load forms, list their boxes, compare old vs new
├── planning/      The human-approved plan, plus simple copy rules
├── extraction/    Fill only new boxes: fake for offline tests, OpenAI/Azure for real runs
├── engine/        Run an approved plan over records, safely
├── verification/  Check outputs; offline benchmark counts
├── demo/          Small made-up example with gold questions
└── cli/           The extract-migrate command line
```

Plain-English map of every module: [docs/modules.md](https://github.com/saikamalk/extraction-schema-migration-compiler/blob/main/docs/modules.md)

Old flat import paths (like `extract_migrate.plan`) still work.
They only re-export names from the new packages.

## What is built, and what is not

**Built and working so far:**

- Compare old and new forms, and sort every change safely
- Human-approved plans that cannot be secretly edited after approval
- Simple copy rules: rename, move, number type change, label mapping,
  constant value, approved removal
- Fill only new boxes from evidence, with citations, blank when no proof
- Locked boxes can never be overwritten; checked value by value
- A note for every change: where did this value come from
- Safe file writing, failure file, manifest written last
- Offline demo, offline benchmark, and tests
- Real model connection for OpenAI and Azure OpenAI, same shape as the
  fake extractor: citations required, blank when no proof, call cap as
  a spend guard, token counts in the run manifest
  (see [docs/connect-real-model.md](https://github.com/saikamalk/extraction-schema-migration-compiler/blob/main/docs/connect-real-model.md))
- Five measured real-model tests: 60 records, partial vs full
  re-extraction on Azure GPT-4.1-mini. In the strongest clean test,
  both ways got the complete original document and exact field
  specs (allowed values and types). Both migrated 60/60 with
  420/420 gold boxes correct; partial used 30,785 tokens vs 63,564
  for full. In messy-document tests (typos, chatter, shuffled
  facts, mixed date formats, a distractor), accuracy was about
  equal before date boxes got an exact format rule; after that fix,
  partial scored 420/420 vs 398/420 for full, used 42,818 tokens
  vs 77,472, changed 0 locked values vs 34, and guessed no blank
  boxes while full guessed 22
  (see [docs/real-model-benchmark.md](https://github.com/saikamalk/extraction-schema-migration-compiler/blob/main/docs/real-model-benchmark.md))

- Parallel work and pause-and-resume: `--concurrency N` works on
  several records at once (output order still matches input order,
  call caps stay hard, rate-limit retries back off), and
  `--checkpoint progress.jsonl` records each finished record so
  `--resume` continues without re-calling the model for finished
  records. Resume refuses if the plan or input file changed.

- Field specs: the extractor is told each box's exact allowed values
  and type (for example `event_type` must be exactly `earnings_call`),
  so format mistakes are prevented, not just caught. Date boxes must
  answer in ISO format (`YYYY-MM-DD`); clear date answers in other
  formats are rewritten to ISO, ambiguous ones are never guessed.

**Not built yet:**

- Live databases, like Neo4j or Azure AI Search
- A website or dashboard, login, or billing
- A larger real-document quality test (the first measured test used
  60 synthetic records and one model)

## Honest limits

- This project does **not** claim to be first or unique.
  Similar tools already exist. See "Prior art" below.
- The offline benchmark number, 180 vs 780, counts **requested
  boxes** with a fake extractor. The strongest clean real-model
  test (complete documents and field specs for both ways) measured
  30,785 vs 63,564 tokens, with equal 420/420 accuracy
  on 60 synthetic records with one model. The messy-document retest
  after the date-format fix measured 42,818 vs 77,472 tokens with
  420/420 vs 398/420 exact-match accuracy. That is evidence for
  this setup, **not** a general
  savings or quality guarantee.
- "Locked" means the value was not changed by this tool.
  It does not prove the old value was correct.
- Evidence is held in memory. That is fine at demo scale,
  not yet for very large document sets.
- If the original documents are lost, new boxes cannot be filled.
  Then the tool can only compare forms and copy old answers.
- Some form shapes are not supported yet: multi-branch unions,
  recursive models, and set containers. The tool reports them
  instead of guessing.

## Prior art, in simple words

Other tools already cover parts of this problem:

| Tool | What it already does | How this project is different |
|---|---|---|
| [pyrmute](https://pypi.org/project/pyrmute/) | Versions Pydantic models, compares forms, runs copy rules | This project also fills new boxes from the original document, with citations and locked-value notes |
| [jsonschema-changelog](https://pypi.org/project/jsonschema-changelog/) | Finds and sorts JSON Schema changes | This project is Pydantic-first and runs the full approved-plan workflow |
| [FalkorDB GraphRAG SDK](https://docs.falkordb.com/graphrag/ontology-evolution) | Graph form changes, rename/remove, AI backfill for new attributes | This project draws a clear line between copy rules and AI filling, and checks gold questions; no live graph |
| [KGCL / Ontology Access Kit](https://incatools.github.io/kgcl/) | Describes and compares knowledge-graph form changes | This project adds a small impact check over supplied data and gold questions |
| Neo4j migration tools | Versioned graph database migration | No live Neo4j connection in version 1 |

The difference we aim for is the full safe workflow in one place:
careful comparison, human approval, copy rules, evidence-cited filling,
blank when no proof, locked-value checks, change notes, safe outputs,
and offline verification.

## Roadmap

1. Measure real quality and real cost on the frozen held-out test set,
   partial vs full re-extraction with the same model.
2. Evidence index for very large document sets (parallel work and
   pause-and-resume are built; evidence is still held in memory).
3. Add adapters for live systems, like graph databases and search indexes.

## Development

```bash
pip install -e ".[dev]"
pytest -q
extract-migrate demo --offline --json
extract-migrate benchmark --json
```

Needs Python 3.11 or newer, Pydantic 2.x, and PyYAML.
YAML is read with the safe loader only.
Plan files can name copy rules, but they can never run free code.

## License

MIT. See [LICENSE](https://github.com/saikamalk/extraction-schema-migration-compiler/blob/main/LICENSE).
