# Module map, in simple words

The public name is **FieldLock**: `from fieldlock import migrate`.
The engine code lives in small packages under `src/extract_migrate/`
(the old import name, kept so nothing breaks). `src/fieldlock/` is a
thin front door that re-exports the public names.
Each package has one job.
Each package can be reused on its own through its public names.

## How the packages depend on each other

```text
core  <-  schema / planning / extraction  <-  engine  <-  verification / demo / cli
```

Read it like this: `core` depends on nothing.
`engine` uses `schema`, `planning`, and `extraction`.
The command line sits on top and only calls the other packages.
There are no circular imports.

## Front door — wizard and Python API

| File | Job |
|---|---|
| `fieldlock/__init__.py` | Public names: `migrate`, plan helpers, version |
| `extract_migrate/api.py` | One `migrate()` function: check inputs, build plan, approve, run, verify |
| `extract_migrate/wizard.py` | `fieldlock run`: simple questions, plain-English plan, approval, simple report |

## core — small shared helpers

| File | Job |
|---|---|
| `core/canonical.py` | Turn any value into stable text, hash it, compare values fairly |
| `core/paths.py` | Read, write, and delete one box using a path like `company.name` |
| `core/errors.py` | The error types, so failures get clear messages and exit codes |

## schema — form designs

A schema is a form design. A field is one box on the form.

| File | Job |
|---|---|
| `schema/loading.py` | Load a Pydantic model from text like `myapp.schemas:RecordV1` |
| `schema/snapshot.py` | List every box on a form, with type, default, and rules; compute the form fingerprint |
| `schema/diff.py` | Compare old and new forms; sort every change into a safe group |

This package never changes records.
When a change is unclear, it says "ask a human". It never guesses.

## planning — the human-approved plan

| File | Job |
|---|---|
| `planning/plan.py` | The plan itself: save, load, check, approve, fingerprint |
| `planning/transforms.py` | Simple copy rules that need no AI, like rename and label mapping |
| `planning/cross_checks.py` | Cross-field checks: do two boxes agree? Fixed rule registry, no free code |

Nothing runs without an approved plan.
Editing the plan after approval makes the approval invalid.
Plan files can only name copy rules and cross-field checks from fixed lists.
They can never run free code.

## extraction — fill only the new boxes

| File | Job |
|---|---|
| `extraction/types.py` | The shapes: evidence, request, answer envelope, extractor interface |
| `extraction/fake.py` | Fake extractor for offline tests; returns fixed answers |
| `extraction/validation.py` | Check answers: right boxes only, citations present, values fit the form |

Evidence means pieces of the original document.
Leaving a box blank when there is no proof is called abstention.

Real AI model connections exist: `extraction/providers.py` holds the
OpenAI and Azure OpenAI adapters, through the same extractor shape.
The fake extractor remains the offline default for tests and the demo.
Setup: [connect-real-model.md](connect-real-model.md).
Measured real-model numbers: [real-model-benchmark.md](real-model-benchmark.md).

## engine — run the plan over records

| File | Job |
|---|---|
| `engine/io.py` | Read records one line at a time; stream evidence into a temporary SQLite index on disk and look pieces up by ID |
| `engine/record.py` | Migrate one record: copy rules first, fill new boxes, protect locked boxes, write change notes |
| `engine/runner.py` | Run over a whole file; write outputs safely, manifest last |

Locked boxes can never be overwritten.
Every change gets a provenance note: where did this value come from?
Records that fail go to a dead-letter file with the reason.
They are never silently dropped or silently changed.

Note: evidence from a file is not held in memory.
It is streamed into a temporary SQLite index on disk
(Python's built-in `sqlite3`, no new dependency),
looked up by `evidence_id` or `record_id` as each record needs it,
and deleted when the run ends.
Small evidence already in memory (demo, tests, benchmark)
can stay in memory.
Duplicate evidence IDs are a clear error.
A record naming a missing evidence ID skips that piece,
so the answer stays blank instead of being guessed.

## verification — check the results

| File | Job |
|---|---|
| `verification/checks.py` | Re-read outputs; check locked values, form fit, and manifest |
| `verification/benchmark.py` | Offline benchmark: count requested boxes for three approaches |

The benchmark result, 180 vs 780, counts requested boxes
in an offline test with a fake extractor.
It is not proof of money saved, speed, or AI quality.

## demo — a small made-up example

| File | Job |
|---|---|
| `demo/schemas.py` | Old and new demo form designs |
| `demo/fixture.py` | Made-up records, evidence, and fixed answers |
| `demo/gold.py` | Five gold questions; one passes only if a box stays blank |
| `demo/runner.py` | Build the demo plan and run the full migration offline |

All demo names are fictional.
The demo does not inspect a live graph database or search index.

## cli — the command line

| File | Job |
|---|---|
| `cli/app.py` | Parse commands, call the right package, print results, return exit codes |

Commands: `diff`, `plan`, `validate-plan`, `approve-plan`,
`migrate`, `verify`, `benchmark`, `demo`.

The command line contains no migration logic itself.

## Old import paths still work

Older code may import flat paths like these:

```python
from extract_migrate.plan import MigrationPlan
from extract_migrate.errors import PlanError
```

These still work.
The flat files at the top of `src/extract_migrate/` only re-export names
from the new packages.
New code should import from the packages:

```python
from extract_migrate.planning import MigrationPlan
from extract_migrate.core import PlanError
```
