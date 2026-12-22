"""Observability example: watch a FieldLock run with callback hooks.

FieldLock core has zero tracing dependencies. You pass ``hooks=`` an
object (or dict of callables) with any of these methods:

    on_extraction(event)  one AI extraction call finished
    on_record(event)      one record migrated or dead-lettered
    on_finish(event)      the whole run finished (summary counts)

Events are plain dicts with ids, field names, counts, and statuses —
never record values or document text — so they are safe to send to a
tracing service. A hook that raises never fails the migration; the
error is counted as ``hook_errors`` in the report. With
``concurrency > 1`` hooks run on worker threads, so keep shared
state behind a lock (as below).

Run the offline demo (standard library only, no API key):

    python examples/observability/hook_example.py

Optional tracing backends (install separately, only if you use them):

    pip install opentelemetry-sdk        # then: --otel
    pip install langfuse                 # then: --langfuse

Honest limit: hooks fire *after* each extraction/record finishes, so
a span created here marks completion and carries the outcome; it does
not measure how long the model call itself took.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from fieldlock import migrate  # noqa: E402

SAMPLE = Path(__file__).resolve().parents[1] / "sample-input"


class RecordV1(BaseModel):
    company: str
    person: str
    job_title: str


class RecordV2(BaseModel):
    company: str
    person: str
    job_title: str
    founded_city: str | None = None
    working_since: int | None = None


class JsonLinesHooks:
    """Default example: print one JSON line per event (stdlib only).

    The same shape works for logging, metrics counters, or writing
    events to a file your log pipeline already collects.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()  # hooks may run on worker threads

    def _emit(self, name: str, event: dict[str, Any]) -> None:
        with self._lock:
            print(json.dumps({"hook": name, **event}, sort_keys=True))

    def on_extraction(self, event: dict[str, Any]) -> None:
        self._emit("on_extraction", event)

    def on_record(self, event: dict[str, Any]) -> None:
        self._emit("on_record", event)

    def on_finish(self, event: dict[str, Any]) -> None:
        self._emit("on_finish", event)


class OpenTelemetryHooks:
    """Send each event as an OpenTelemetry span (optional dependency).

    Works with any OTel backend/exporter you configure in your app,
    including Langfuse's OpenTelemetry ingestion. FieldLock itself
    never imports opentelemetry; only this example class does, and
    only when you construct it.
    """

    def __init__(self, tracer_name: str = "fieldlock") -> None:
        try:
            from opentelemetry import trace
        except ImportError as exc:
            raise RuntimeError(
                "OpenTelemetryHooks needs: pip install opentelemetry-sdk"
            ) from exc
        self._tracer = trace.get_tracer(tracer_name)
        self._lock = threading.Lock()

    def _span(self, name: str, event: dict[str, Any]) -> None:
        # Span attributes must be scalars; join lists for readability.
        attributes = {
            f"fieldlock.{key}": (
                ",".join(str(v) for v in value)
                if isinstance(value, list) else value)
            for key, value in event.items()
            if isinstance(value, (str, int, float, bool, list))
        }
        with self._lock, self._tracer.start_as_current_span(
                f"fieldlock.{name}", attributes=attributes):
            pass  # completion marker; see module docstring

    def on_extraction(self, event: dict[str, Any]) -> None:
        self._span("extraction", event)

    def on_record(self, event: dict[str, Any]) -> None:
        self._span("record", event)

    def on_finish(self, event: dict[str, Any]) -> None:
        self._span("finish", event)


class LangfuseHooks:
    """Send each event to Langfuse (optional dependency).

    Langfuse SDK versions differ in their event API, so this adapter
    tries the known entry points and tells you clearly if yours is
    different. Alternatively, use OpenTelemetryHooks with Langfuse's
    OpenTelemetry ingestion and skip this class. Credentials come
    from the usual LANGFUSE_* environment variables; none are read
    or stored by FieldLock.
    """

    def __init__(self) -> None:
        try:
            from langfuse import Langfuse
        except ImportError as exc:
            raise RuntimeError(
                "LangfuseHooks needs: pip install langfuse") from exc
        self._client = Langfuse()
        self._lock = threading.Lock()

    def _event(self, name: str, event: dict[str, Any]) -> None:
        with self._lock:
            create_event = getattr(self._client, "create_event", None)
            legacy_event = getattr(self._client, "event", None)
            if callable(create_event):
                create_event(name=f"fieldlock.{name}", metadata=event)
            elif callable(legacy_event):
                legacy_event(name=f"fieldlock.{name}", metadata=event)
            else:
                raise RuntimeError(
                    "This Langfuse SDK version has no create_event/event "
                    "method; adapt LangfuseHooks._event to your SDK, or "
                    "use OpenTelemetryHooks with Langfuse OTel ingestion.")

    def on_extraction(self, event: dict[str, Any]) -> None:
        self._event("extraction", event)

    def on_record(self, event: dict[str, Any]) -> None:
        self._event("record", event)

    def on_finish(self, event: dict[str, Any]) -> None:
        self._event("finish", event)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--otel", action="store_true",
                       help="send events as OpenTelemetry spans")
    group.add_argument("--langfuse", action="store_true",
                       help="send events to Langfuse")
    args = parser.parse_args()

    if args.otel:
        hooks: Any = OpenTelemetryHooks()
    elif args.langfuse:
        hooks = LangfuseHooks()
    else:
        hooks = JsonLinesHooks()

    with tempfile.TemporaryDirectory() as tmp:
        result = migrate(
            old=RecordV1, new=RecordV2,
            records=SAMPLE / "records.jsonl",
            evidence=SAMPLE / "evidence.jsonl",
            out_dir=Path(tmp) / "out",
            approved_by="observability-example",
            provider="fake",  # offline; swap for "azure"/"openai"
            fixtures=SAMPLE / "fixtures.json",
            hooks=hooks,
        )
    print(f"migrated={result['migrated_records']} "
          f"locked_violations={result['locked_field_violations']} "
          f"hook_errors={result.get('hook_errors', 0)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
