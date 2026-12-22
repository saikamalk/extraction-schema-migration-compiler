# FieldLock

**Lock correct fields. Fill only what's new.**

Update AI-extracted records when the form changes — without redoing everything.

*Formerly Extraction Schema Migration Compiler. Old links and the old
`extract-migrate` command still work.*

![Terminal demo: fieldlock demo --offline passes 5/5 gold questions with 0 locked-field violations, then fieldlock run on the sample input updates 2 records with 0 locked fields changed](docs/assets/fieldlock-demo.gif)

*Real captured output, trimmed for readability: `...` marks skipped
lines in the demo's long JSON report and the sample run's final file
list. No number is edited. Regenerate it with
`python scripts/make_demo_gif.py` (needs Pillow, a docs-only tool).*

## The problem, in simple words

A school office has 10,000 student report cards.
Then the report card form changes.
A new box is added. One box gets a new name. One box splits into two.

The bad way: throw away all cards and fill every box again.
That is slow and costly.
Worse, correct marks can change by mistake.

FieldLock's way:

- Correct boxes stay **locked**. Locked means: do not touch.
- Renamed boxes are simply copied by a safe rule. No AI needed.
- Only the **new boxes** are filled, by looking at the original paper.
- If the paper does not say the answer, we leave it blank. We never guess.
- A human checks and approves the plan before anything changes.

The real version: companies use AI to read documents and fill a form —
company name, person name, job title. Later the form changes and new
boxes are added, like "Founded in which city?" Today, teams often
re-read every document and fill every box again. That costs money, and
correct answers can change between runs. FieldLock fills only the new
boxes. Old correct answers stay locked. Every new answer carries a
small proof note: where did this value come from?

## What you give

Four things. Sample files you can copy are in
[examples/sample-input/](https://github.com/saikamalk/fieldlock/tree/main/examples/sample-input).

**1. Old form design** — the boxes the old form had, as a Python
(Pydantic) model:

```python
class RecordV1(BaseModel):
    company: str
    person: str
    job_title: str
```

**2. New form design** — the same boxes, plus the new ones:

```python
class RecordV2(BaseModel):
    company: str
    person: str
    job_title: str
    founded_city: str | None = None    # new box
    working_since: int | None = None   # new box
```

**3. Old filled records** — `records.jsonl`, one record per line:

```json
{"record_id": "rec-001", "data": {"company": "Northstar Robotics", "person": "Mira Rao", "job_title": "CTO"}, "evidence_ids": ["ev-001"]}
```

**4. Original document text** — `evidence.jsonl`, one text piece per line:

```json
{"evidence_id": "ev-001", "record_id": "rec-001", "document_id": "doc-1", "text": "Mira Rao joined Northstar Robotics in 2021. Northstar Robotics was founded in Pune.", "source_hash": "sha256:..."}
```

No images are needed. If your documents are scanned images or PDFs,
another tool must first turn them into text (PDF reader or OCR).
FieldLock starts after that step.

Full guide: [docs/input-data.md](https://github.com/saikamalk/fieldlock/blob/main/docs/input-data.md)

## What you get

One output folder with:

| File | What it is | Why it helps |
|---|---|---|
| `migrated.jsonl` | Your records in the new form | Load straight into your database, search, or graph |
| `dead-letter.jsonl` | Records that failed, with the reason | Nothing silently disappears; fix only these |
| `provenance.jsonl` | Proof note for every new answer | Anyone can audit where each value came from |
| `plan.yaml` | The exact plan a human approved | Editing it after approval cancels the approval |
| manifest file | "Run complete" marker, counts, tokens | Half-finished runs are never mistaken for done |

Plus a simple report: records updated, records failed safely,
locked fields changed (must be 0), AI calls, and tokens used.

## How this reduces code change

Every form change today usually means new code in four places:

| Step | Without FieldLock | With FieldLock |
|---|---|---|
| Prompt | Rewrite the extraction prompt for all fields | No prompt change; FieldLock builds it from the new boxes only |
| Migration script | Write a one-time script to copy/rename fields | Edit the form model; copy rules are generated |
| Re-extraction | Re-run AI over every document, every field | AI fills only new boxes; locked answers are never re-asked |
| Safety checks | Hand-write checks that old values did not change | Built in: locked check, citations, blank-if-no-proof, verify report |

So a form change becomes: **edit the form model, read the plain-English
plan, approve it.** That is the whole code change.

## Quick start

```bash
pip install fieldlock   # PyPI upload pending; until then install from GitHub release wheel
fieldlock demo --offline
```

Demo result: 3 records migrated, 0 locked boxes changed,
5 of 5 gold questions passed. No API key needed.

### One command for real data

Interactive — FieldLock asks simple questions, shows the plan in plain
English, and waits for your approval:

```bash
fieldlock run
```

Or with flags:

```bash
fieldlock run --v1 schemas:RecordV1 --v2 schemas:RecordV2 \
  --records records.jsonl --evidence evidence.jsonl \
  --out-dir fieldlock-out --provider azure --provider-max-calls 200 \
  --approved-by your-name --yes
```

Try it offline with the sample files:

```bash
cd examples/sample-input
fieldlock run --v1 schemas:RecordV1 --v2 schemas:RecordV2 \
  --records records.jsonl --evidence evidence.jsonl \
  --fixtures fixtures.json --approved-by your-name --yes
```

### Python API

```python
from fieldlock import migrate
from myapp.schemas import RecordV1, RecordV2

result = migrate(
    old=RecordV1, new=RecordV2,
    records="records.jsonl", evidence="evidence.jsonl",
    out_dir="fieldlock-out",
    approved_by="your-name",       # a named human approved the plan
    provider="azure",              # or "openai", or "fake" for offline tests
    provider_max_calls=200,        # hard spend guard
)
print(result["migrated_records"], result["locked_field_violations"])
```

## How it works

1. **Compare** the old form and the new form.
2. **Sort every box**: locked, copy rule, default value,
   AI fills from document, ask a human, removed, or not supported.
3. **Show the plan** in plain English. A human approves it.
   Editing the plan after approval cancels the approval.
4. **Copy first.** Safe rules run first. No AI needed for these.
5. **Fill only new boxes.** The AI reads the original document,
   fills only new boxes, and cites the proof. No proof means blank.
6. **Check locked boxes** value by value. If one changed, the record
   fails safely — it is never silently changed.
7. **Write safely.** Temporary files first, checked, then moved into
   place. The manifest is written last: it means "this run is complete."

Detail: [docs/how-it-works.md](https://github.com/saikamalk/fieldlock/blob/main/docs/how-it-works.md) ·
Lists of items and cross-field checks: [docs/nested-and-cross-field.md](https://github.com/saikamalk/fieldlock/blob/main/docs/nested-and-cross-field.md) ·
Real model setup: [docs/connect-real-model.md](https://github.com/saikamalk/fieldlock/blob/main/docs/connect-real-model.md) ·
Interview answers: [docs/interview-answers.md](docs/interview-answers.md) ·
Observability hooks example: [examples/observability/](examples/observability/README.md)

### Step-by-step commands (advanced)

The wizard runs these gates for you. They remain available when you
want full control, for example to record a human decision on an
unclear change:

```bash
fieldlock diff --v1 myapp.schemas:RecordV1 --v2 myapp.schemas:RecordV2 --out diff.json
fieldlock plan --diff diff.json --out migration.yaml
fieldlock validate-plan migration.yaml --v1 myapp.schemas:RecordV1 --v2 myapp.schemas:RecordV2
fieldlock approve-plan migration.yaml --approved-by "your-name"
fieldlock migrate --plan migration.yaml --v1 myapp.schemas:RecordV1 --v2 myapp.schemas:RecordV2 \
  --input records.jsonl --evidence evidence.jsonl \
  --output migrated.jsonl --dead-letter dead-letter.jsonl --provenance provenance.jsonl
fieldlock verify --plan migration.yaml --v2 myapp.schemas:RecordV2 \
  --input records.jsonl --output migrated.jsonl
```

> Warning: loading a form design runs trusted local Python code.
> Only load code you trust.

### Words we use

| Simple word | Technical word |
|---|---|
| Form design | Schema |
| One box on the form | Field |
| Reading a document and filling the form | Structured extraction |
| Do not touch | Locked field |
| Original paper | Retained source evidence |
| Leave blank when there is no proof | Abstention |
| Note saying where a value came from | Provenance |

## Measured results (honest)

60 made-up records, Azure GPT-4.1-mini, partial (FieldLock) vs full
re-extraction (fill every box again). Full report:
[docs/real-model-benchmark.md](https://github.com/saikamalk/fieldlock/blob/main/docs/real-model-benchmark.md)

- **Messy documents, latest test** (typos, chatter, shuffled facts,
  mixed date formats, a distractor; both ways got complete documents
  and exact field specs): FieldLock **420/420** gold boxes correct vs
  **398/420** for full; **42,818 tokens vs 77,472**; locked values
  changed **0 vs 34**; guessed blank boxes **0 vs 22**.
- **Clean documents, strongest baseline:** both ways 60/60 migrated
  and 420/420 correct; FieldLock used 30,785 tokens vs 63,564 —
  about half — with locked values protected by construction.
- Earlier tests (short evidence; complete documents without field
  specs) showed larger quality gaps. They are in the report with
  their caveats, not hidden.

This is evidence for this setup — synthetic records, one model,
single runs — **not** a general savings or quality guarantee.

## What is built, and what is not

**Built:** form comparison and safe sorting, human-approved plans,
copy rules (rename, move, type change, label mapping, default,
approved removal), AI filling with citations and blank-if-no-proof,
locked-value checks, proof notes, safe outputs, one-command wizard,
Python API, OpenAI/Azure adapters with hard call cap, parallel runs
(`--concurrency`), rate-limit retry, pause-and-resume
(`--checkpoint`/`--resume`), optional observability hooks for
logging/tracing (`on_extraction` / `on_record` / `on_finish`, no new
dependencies; see [examples/observability/](examples/observability/README.md)),
offline demo and tests. Lists of items
(`items: list[Item]`) are migrated item by item, matched by a key
declared in the plan, and plans can declare cross-field checks —
for example a new `risk_tier` must agree with the locked `score`.
See [docs/nested-and-cross-field.md](https://github.com/saikamalk/fieldlock/blob/main/docs/nested-and-cross-field.md).

**Not built yet:** live database adapters (Neo4j, Azure AI Search),
a website/dashboard, login, or billing.

## Honest limits

- This project does **not** claim to be first or unique.
  Similar tools already exist. See "Prior art" below.
- "Locked" means the value was not changed by this tool.
  It does not prove the old value was correct.
- Input is text. PDFs/images need a PDF reader or OCR first.
- If the original documents are lost, new boxes cannot be filled.
  Then FieldLock can only compare forms and copy old answers.
- Evidence from a file is streamed into a temporary SQLite index
  on disk and read back piece by piece, so it does not all have to
  fit in memory. The index needs free disk space about the size of
  the evidence file, and it is deleted when the run ends. Records
  and results are still collected in memory during a run, so very
  large record sets are still a limit.
- Some form shapes are not supported yet: multi-branch unions
  (including discriminated unions like `list[Cat | Dog]`),
  recursive models, and set containers. FieldLock reports them
  instead of guessing.
- List items need a stable key box (like `id`) for per-item AI
  filling. Without one, only in-place copy rules and defaults run
  inside items. Added items are taken only when the plan opts in;
  removed items only with destructive approval.

## Prior art, in simple words

| Tool | What it already does | How FieldLock is different |
|---|---|---|
| [pyrmute](https://pypi.org/project/pyrmute/) | Versions Pydantic models, compares forms, runs copy rules | FieldLock also fills new boxes from the original document, with citations and locked-value proof notes |
| [jsonschema-changelog](https://pypi.org/project/jsonschema-changelog/) | Finds and sorts JSON Schema changes | FieldLock is Pydantic-first and runs the full approved-plan workflow |
| [FalkorDB GraphRAG SDK](https://docs.falkordb.com/graphrag/ontology-evolution) | Graph form changes, rename/remove, AI backfill for new attributes | FieldLock draws a clear line between copy rules and AI filling, and checks gold questions; no live graph |
| [KGCL / Ontology Access Kit](https://incatools.github.io/kgcl/) | Describes and compares knowledge-graph form changes | FieldLock adds a small impact check over supplied data and gold questions |
| Neo4j migration tools | Versioned graph database migration | No live Neo4j connection yet |

The difference we aim for is the full safe workflow in one place:
careful comparison, human approval, copy rules, evidence-cited
filling, blank when no proof, locked-value checks, proof notes,
safe outputs, and offline verification.

## Project structure

```text
src/fieldlock/          Public name: `from fieldlock import migrate`
src/extract_migrate/    Engine (old import name, still works)
├── api.py              Python API: one migrate() function
├── wizard.py           One-command `fieldlock run` flow
├── core/               Small shared helpers: hashes, field paths, errors
├── schema/             Load forms, list their boxes, compare old vs new
├── planning/           The human-approved plan, plus copy rules
├── extraction/         Fill only new boxes: fake offline, OpenAI/Azure real
├── engine/             Run an approved plan over records, safely
├── verification/       Check outputs; offline benchmark counts
├── demo/               Small made-up example with gold questions
└── cli/                The fieldlock command line
```

Plain-English map: [docs/modules.md](https://github.com/saikamalk/fieldlock/blob/main/docs/modules.md)

## Development

```bash
pip install -e ".[dev]"
pytest -q
fieldlock demo --offline --json
fieldlock benchmark --json
```

Needs Python 3.11 or newer, Pydantic 2.x, and PyYAML.
YAML is read with the safe loader only.
Plan files can name copy rules, but they can never run free code.

## License

MIT. See [LICENSE](https://github.com/saikamalk/fieldlock/blob/main/LICENSE).
