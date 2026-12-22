"""Optional observability hooks: tell the outside world what happened.

Purpose: let a caller watch a migration run — for logging, metrics, or
tracing tools such as Langfuse or OpenTelemetry — without FieldLock
depending on any of those tools. This module is standard library only.

A hooks object may define any subset of three methods. Each receives
one plain dict (the event). A plain dict mapping names to callables
works too::

    class MyHooks:
        def on_extraction(self, event): ...  # one AI extraction call
        def on_record(self, event): ...      # one record finished
        def on_finish(self, event): ...      # whole run finished

    migrate(..., hooks=MyHooks())

Events never contain record values or document text — only ids, field
names, counts, and statuses — so they are safe to send to a tracing
service. See examples/observability/ for Langfuse/OpenTelemetry-style
examples.

Rules:
- Hooks are optional. With no hooks, behaviour is unchanged.
- A hook that raises never fails the migration. The error is counted
  and reported as ``hook_errors`` in the run manifest/report.
- With ``concurrency > 1``, hooks are called from worker threads, so
  a hooks object must be thread-safe (a lock around shared state).
- ``on_finish`` fires only for a completed run (including dry runs),
  not when a guardrail stops the run or approval is refused.
"""
from __future__ import annotations

from typing import Any, Callable, Protocol, runtime_checkable


@runtime_checkable
class MigrationHooks(Protocol):
    """The hook interface. Implement any subset of these methods."""

    def on_extraction(self, event: dict[str, Any]) -> None:
        """One extraction call finished (status ok or error)."""
        ...

    def on_record(self, event: dict[str, Any]) -> None:
        """One record finished: migrated, or dead-lettered safely."""
        ...

    def on_finish(self, event: dict[str, Any]) -> None:
        """The whole run finished; event carries the summary counts."""
        ...


def emit_hook(hooks: Any, name: str, event: dict[str, Any],
              errors: list[str] | None = None) -> None:
    """Call one hook if present; never let it break the migration."""
    if hooks is None:
        return
    callback: Callable[[dict[str, Any]], None] | None
    if isinstance(hooks, dict):
        callback = hooks.get(name)
    else:
        callback = getattr(hooks, name, None)
    if callback is None:
        return
    try:
        callback(event)
    except Exception as exc:  # noqa: BLE001 - observability must not kill the run
        if errors is not None:
            errors.append(f"{name}: {exc!r}")
