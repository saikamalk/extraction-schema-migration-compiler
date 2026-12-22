# Observability example: tracing a FieldLock run

FieldLock core has **zero tracing dependencies** (runtime deps are
only Pydantic 2 and PyYAML). Instead, the Python API accepts optional
callback hooks. You bring your own logging, metrics, Langfuse, or
OpenTelemetry code; FieldLock just calls it.

## The hook interface

Pass `hooks=` to `migrate()` — an object with any subset of these
methods, or a plain dict mapping names to callables:

```python
from fieldlock import migrate

class MyHooks:
    def on_extraction(self, event): ...  # one AI extraction call finished
    def on_record(self, event): ...      # one record migrated / dead-lettered
    def on_finish(self, event): ...      # whole run finished

result = migrate(
    old=RecordV1, new=RecordV2,
    records="records.jsonl", evidence="evidence.jsonl",
    out_dir="fieldlock-out", approved_by="your-name",
    provider="azure", provider_max_calls=200,
    hooks=MyHooks(),
)
```

### Events

Each event is a plain dict. Events carry **ids, field names, counts,
and statuses — never record values or document text** — so they are
safe to send to a tracing service.

| Hook | When | Event fields |
|---|---|---|
| `on_extraction` | After one extraction call and its citation check | `record_id`, `status` (`ok`/`error`), `extractor`, `dirty_fields`, `evidence_ids`, plus `filled_fields` / `abstained_fields` on success, `error` on failure |
| `on_record` | After one record finishes | `record_id`, `index`, `status` (`migrated`/`dead_letter`), `provenance_rows`, plus `stage` / `error_code` for dead letters |
| `on_finish` | After the whole run (including dry runs) | `dry_run`, `plan_id`, `plan_fingerprint`, `input_records`, `migrated_records`, `dead_letter_records`, `extraction_calls`, `resumed_records`, `extractor`, and `provider_usage` when a real provider reported tokens |

### Rules

- Hooks are optional. With no hooks, behaviour and report shape are
  unchanged.
- A hook that raises **never fails the migration**. Failures are
  counted and returned as `hook_errors` in the report.
- With `concurrency > 1`, hooks are called from worker threads, so
  your hooks object must be thread-safe (a lock around shared state,
  as in the example).
- `on_finish` fires only for a completed run (or dry run) — not when
  a guardrail stops the run or approval is refused.
- Records restored from a checkpoint on `--resume` are not
  re-emitted; they were reported in the run that finished them.
- Hooks fire *after* each extraction/record finishes, so a span you
  create marks completion and carries the outcome; it does not
  measure model-call duration.
- Hooks are a library feature today. The `fieldlock run` wizard and
  step-by-step CLI commands do not take hooks.

## Run the example

Standard library only, offline, no API key — prints one JSON line
per event:

```bash
python examples/observability/hook_example.py
```

Optional backends, installed separately only if you use them:

```bash
pip install opentelemetry-sdk
python examples/observability/hook_example.py --otel

pip install langfuse   # plus the usual LANGFUSE_* env vars
python examples/observability/hook_example.py --langfuse
```

`hook_example.py` contains three adapters:

- `JsonLinesHooks` — the default; the same shape works for logging
  or metrics counters.
- `OpenTelemetryHooks` — one span per event, works with any OTel
  exporter you configure, including Langfuse's OpenTelemetry
  ingestion.
- `LangfuseHooks` — direct Langfuse events. SDK versions differ in
  their event API, so the adapter tries the known entry points and
  fails with a clear message if yours is different; the OTel route
  above avoids that coupling.

The `langfuse` / `opentelemetry` imports are guarded and happen only
when you construct those classes. Nothing in FieldLock core imports
them.
