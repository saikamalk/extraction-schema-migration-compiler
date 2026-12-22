# Extraction Schema Migration Compiler

Deterministic-first migration for versioned Pydantic extraction records.

When an LLM extraction schema evolves (v1 → v2), historical records usually get
fully re-extracted: expensive, and it silently rewrites fields that were already
validated. This tool takes the opposite approach:

1. **Diff** the Pydantic v1/v2 schemas conservatively and classify every change
   (unchanged/locked, deterministic transform, default backfill, semantic
   re-extraction, ambiguous/human, removed/destructive, unsupported).
2. **Plan** the migration as a human-reviewable YAML file. Approval binds the
   exact plan content with a fingerprint — editing operations, limits or the
   evidence policy after approval invalidates it.
3. **Transform** deterministically where safe (rename/move with locked-value
   lineage, lossless `int → float`, explicit enum maps, constants, acknowledged
   drops). YAML can only name registered transforms; it can never execute code.
4. **Re-extract only dirty semantic fields** from retained source evidence,
   through one envelope contract validated per field with a Pydantic
   `TypeAdapter` that preserves the target annotation *and* its field
   constraints. Extractors must cite supplied evidence or abstain; extra or
   locked keys and invalid citations are rejected.
5. **Merge with locked-field immutability**: canonical locked values (including
   rename lineage source → target) must be identical before/after, or the
   record dead-letters. The complete v2 record is validated before anything is
   written.
6. **Write safely**: sequential JSONL streaming, temp outputs, hash/line-count
   verification, data files promoted first and a run manifest written **last**
   as the commit marker. Existing outputs are never overwritten silently.
   Provenance records hashes, evidence IDs and abstentions — never raw source text.

The narrow promise: declared locked fields are not overwritten by the migration
engine, and every changed value has a recorded origin. That does **not** prove
historical values were correct, that semantic extraction is true, or that a live
graph answers queries correctly. Schema shape cannot prove semantic equivalence,
so ambiguous changes stop for a human decision instead of being guessed.

## Quick start (offline, no API key)

```bash
pip install -e ".[dev]"
extract-migrate demo --offline          # synthetic GraphRAG fixture, 5/5 gold queries
extract-migrate benchmark               # deterministic vs partial vs full workflow metrics
pytest -q
```

## CLI

```bash
# 1. Diff and classify
extract-migrate diff --v1 myapp.schemas:RecordV1 --v2 myapp.schemas:RecordV2 --out diff.json

# 2. Generate an unapproved plan, review/edit the YAML, resolve ambiguous/destructive gates
extract-migrate plan --diff diff.json --out migration.yaml
extract-migrate validate-plan migration.yaml --v1 myapp.schemas:RecordV1 --v2 myapp.schemas:RecordV2

# 3. Approve explicitly (binds the exact plan-content fingerprint)
extract-migrate approve-plan migration.yaml --approved-by "your-name"

# 4. Dry-run, then migrate
extract-migrate migrate --plan migration.yaml --v1 myapp.schemas:RecordV1 --v2 myapp.schemas:RecordV2 \
  --input records.jsonl --evidence evidence.jsonl --dry-run
extract-migrate migrate --plan migration.yaml --v1 myapp.schemas:RecordV1 --v2 myapp.schemas:RecordV2 \
  --input records.jsonl --evidence evidence.jsonl \
  --output migrated.jsonl --dead-letter dead-letter.jsonl --provenance provenance.jsonl \
  --fixtures fixtures.json

# 5. Verify locks, v2 validation, manifest and optional gold labels
extract-migrate verify --plan migration.yaml --v2 myapp.schemas:RecordV2 \
  --input records.jsonl --output migrated.jsonl
```

> Importing schema modules executes trusted local Python code. Only load
> schemas you trust; v1 does not claim sandboxing.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | success / acceptance checks passed |
| 1 | migration completed with record-level dead letters |
| 2 | schema load or input syntax error |
| 3 | unsupported schema construct/comparison |
| 4 | plan invalid, ambiguous, stale or not approved |
| 5 | execution stopped by input error or guardrail |
| 6 | output integrity / overwrite refusal |
| 7 | verification/benchmark acceptance thresholds failed |

## GraphRAG demo fixture

`extract-migrate demo --offline` migrates a synthetic, fictional-company
extraction fixture (Company / Person / Event / Location; `WORKS_FOR` with
`since`/`until`, `ANNOUNCED`, `ACQUIRED` kept in v2, new `FOUNDED_IN`):

- locked company/person/event fields are proven unchanged;
- `event_type` is mapped deterministically via an explicit enum map;
- `works_for.since/until` and `founded_in_location` are extracted only from
  cited evidence, with abstention where evidence is absent;
- the ambiguous `headquarters → headquarters_city/country` split is a
  human-decision abstention, and **correct abstention counts as a gold-query pass**;
- employment lives only on the `WORKS_FOR` relation (no duplicated
  `current_employer` field to keep consistent);
- static impact analysis maps changed paths to impacted gold queries. This is
  fixture-level analysis only — it does not inspect a live graph, indexes,
  query planner or retrieval ranking.

## Benchmark (offline workflow metrics only)

`examples/benchmark/` contains 60 deterministically generated, synthetic
labelled records (40 development / 20 held-out, seed 17) with written
annotation rules (`ANNOTATION.md`, single-annotator limitation disclosed).

The offline benchmark compares deterministic-only, partial and naive full
re-extraction using a deterministic `FakeExtractor`. It reports **request
counts, locked-field violations, v2 validation, abstentions and
reproducibility only**. Fake extraction is not evidence of LLM semantic
quality, token use, latency, cost or savings, and no such claims are made.
A real-provider benchmark (same frozen held-out set, same model/settings,
provider-reported usage) is future work after a provider adapter exists.

Observed on the frozen fixture: partial mode requests 180 fields vs 780 for
full re-extraction, with 0 locked-field violations and reproducible output.

## Prior art and honest positioning

This project does not claim to be first or unique. Related work already covers
parts of the space:

| Prior art | What it already does | Boundary here |
|---|---|---|
| [pyrmute](https://pypi.org/project/pyrmute/) | Alembic-style Pydantic model versioning, schema diffs, migration chains, validated transforms | Extraction-specific semantic re-extraction from retained source, lock provenance, evaluation workflow |
| [jsonschema-changelog](https://pypi.org/project/jsonschema-changelog/) | JSON Schema change detection/classification, migration-script generation | Pydantic-first, extraction-aware plan/execution contract |
| [FalkorDB GraphRAG SDK](https://docs.falkordb.com/graphrag/ontology-evolution) | Ontology evolution, mechanical rename/drop, LLM backfill for added attributes | Field-level deterministic-vs-semantic boundary with gold-query impact reporting, no live graph |
| [KGCL / Ontology Access Kit](https://incatools.github.io/kgcl/) | Knowledge-graph/ontology change representation and diffing | Lightweight static impact layer over supplied snapshots and gold queries |
| Neo4j migration tools | Versioned graph schema/data migration | No live Neo4j integration in v1; static export/snapshot only |

The intended differentiation is the integrated workflow: conservative
classification, fingerprinted human approval, named transforms, evidence-cited
partial re-extraction with abstention, locked-value lineage, provenance,
dead letters, atomic output promotion and reproducible offline verification.

## Scope and limitations (v1)

- Sequential, local, offline-capable. No dashboard, API service, Kafka,
  concurrency, checkpoint/resume, live Neo4j/Azure AI Search adapters,
  authentication, billing or hosted service.
- No real LLM provider adapter yet; `FakeExtractor` is the v1 extractor.
  The extractor protocol is the seam for a future provider adapter.
- Evidence is loaded into memory (demo-scale); historical records stream.
- Without retained source chunks and stable evidence IDs, semantic migration
  is impossible and the tool degrades to diff + deterministic migration.
- Rename/split/merge suggestions are review hints only, never auto-applied.
- Multi-branch unions, recursive models and set containers are reported as
  unsupported rather than migrated implicitly.

## Development

```bash
pip install -e ".[dev]"
pytest -q
extract-migrate demo --offline --json
extract-migrate benchmark --json
```

Requires Python 3.11+, Pydantic 2.x and PyYAML (safe_load/safe_dump only).

## License

MIT — see [LICENSE](LICENSE).
