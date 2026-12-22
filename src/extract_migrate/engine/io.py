"""Read input files: records and evidence.

Purpose: read JSONL files (one JSON object per line) one line at a
time. Evidence from a file is streamed into a temporary SQLite index
on disk (Python's built-in ``sqlite3``, no new dependency), so a big
evidence file does not have to fit in memory. Only the pieces a record
actually needs are read back, by ``evidence_id`` or ``record_id``.
The temporary index file is deleted when the run ends, even if the
run fails.

Small evidence that already lives in memory (the demo, tests, the
benchmark) can stay in memory with :class:`InMemoryEvidence`; a plain
``dict`` of chunks also still works wherever evidence is accepted.

Rules, same as before unless noted:

- Evidence order is preserved: pieces for one record come back in
  file order, and a record's ``evidence_ids`` order is the order sent
  to the extractor.
- A record that names a missing ``evidence_id`` skips that piece, as
  before, so the extractor abstains instead of guessing. Code that
  must have a piece can call ``require()``, which raises a clear
  error for a missing ID.
- Duplicate ``evidence_id`` values are now a clear input error.
  Before, the last piece silently replaced the earlier one, which
  could quietly change what the extractor saw.

What it does NOT do: it does not change records or write output
files. The SQLite file is a throwaway index, not a database you keep:
it is rebuilt from ``evidence.jsonl`` on every run, including a
resumed run.
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Protocol, runtime_checkable
from urllib.parse import quote

from pydantic import ValidationError

from ..core.errors import GuardrailError, InputError
from ..extraction.types import EvidenceChunk

_BATCH = 1000  # rows per INSERT while building the index


def _iter_jsonl_numbered(path: str | Path) -> Iterator[tuple[int, dict[str, Any]]]:
    with Path(path).open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise InputError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
            if not isinstance(obj, dict):
                raise InputError(f"{path}:{lineno}: each line must be a JSON object")
            yield lineno, obj


def iter_jsonl(path: str | Path) -> Iterator[dict[str, Any]]:
    for _lineno, obj in _iter_jsonl_numbered(path):
        yield obj


@runtime_checkable
class EvidenceStore(Protocol):
    """How the engine reads evidence, wherever it is stored.

    ``get`` returns ``None`` for a missing ID (the record then skips
    that piece); ``require`` raises instead. ``for_record`` returns
    a record's pieces in file/insertion order.
    """

    def get(self, evidence_id: str,
            default: EvidenceChunk | None = None) -> EvidenceChunk | None: ...

    def require(self, evidence_id: str) -> EvidenceChunk: ...

    def get_many(self, evidence_ids: Iterable[str]) -> list[EvidenceChunk]: ...

    def for_record(self, record_id: str) -> list[EvidenceChunk]: ...

    def __contains__(self, evidence_id: object) -> bool: ...

    def __len__(self) -> int: ...

    def close(self) -> None: ...


def _missing(evidence_id: str) -> InputError:
    return InputError(
        f"evidence_id not found: {evidence_id!r}. "
        "Check the ID against evidence.jsonl.")


def _invalid(path: str | Path, lineno: int, exc: ValidationError) -> InputError:
    detail = exc.errors()[0]["msg"] if exc.errors() else str(exc)
    return InputError(f"{path}:{lineno}: invalid evidence piece: {detail}")


class InMemoryEvidence:
    """Evidence held in memory. For the demo and tiny inputs only."""

    def __init__(self, chunks: Iterable[EvidenceChunk]
                 | Mapping[str, EvidenceChunk] = ()):
        self._chunks: dict[str, EvidenceChunk] = {}
        items = chunks.values() if isinstance(chunks, Mapping) else chunks
        for chunk in items:
            if chunk.evidence_id in self._chunks:
                raise InputError(
                    f"duplicate evidence_id {chunk.evidence_id!r}; "
                    "each evidence_id must be unique")
            self._chunks[chunk.evidence_id] = chunk

    def get(self, evidence_id: str,
            default: EvidenceChunk | None = None) -> EvidenceChunk | None:
        return self._chunks.get(evidence_id, default)

    def require(self, evidence_id: str) -> EvidenceChunk:
        chunk = self._chunks.get(evidence_id)
        if chunk is None:
            raise _missing(evidence_id)
        return chunk

    def get_many(self, evidence_ids: Iterable[str]) -> list[EvidenceChunk]:
        # Requested order, repeats kept, missing IDs skipped: exactly
        # what the per-ID lookup loop in migrate_record did before.
        return [self._chunks[eid] for eid in evidence_ids
                if eid in self._chunks]

    def for_record(self, record_id: str) -> list[EvidenceChunk]:
        return [c for c in self._chunks.values() if c.record_id == record_id]

    def __contains__(self, evidence_id: object) -> bool:
        return evidence_id in self._chunks

    def __len__(self) -> int:
        return len(self._chunks)

    def __iter__(self) -> Iterator[str]:
        return iter(self._chunks)

    def close(self) -> None:
        pass

    def __enter__(self) -> "InMemoryEvidence":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class SqliteEvidenceIndex:
    """Evidence indexed in a temporary SQLite file on disk.

    Build it with :meth:`from_jsonl`, which streams the evidence file
    line by line; the whole corpus is never held in memory. Lookups
    use one read-only connection per thread, so ``--concurrency``
    workers can read at the same time without sharing a connection.
    ``close()`` closes every connection and deletes the temporary
    file (plus any SQLite side files). Closing while other threads
    are still looking up is not supported; the runner closes only
    after all workers finish.
    """

    def __init__(self, db_path: Path, count: int, *, delete_on_close: bool):
        self._db_path = Path(db_path)
        self._count = count
        self._delete_on_close = delete_on_close
        self._local = threading.local()
        self._connections: set[sqlite3.Connection] = set()
        self._lock = threading.Lock()
        self._closed = False

    # -- building ----------------------------------------------------

    @classmethod
    def from_jsonl(cls, path: str | Path, *,
                   db_path: str | Path | None = None,
                   temp_dir: str | Path | None = None) -> "SqliteEvidenceIndex":
        """Stream ``evidence.jsonl`` into a SQLite index.

        With no ``db_path`` the index is a temporary file that
        ``close()`` deletes. An explicit ``db_path`` is kept after
        ``close()`` (for inspection); it must not already exist, so
        an old index is never silently reused.
        """
        source = Path(path)
        if not source.exists():
            raise InputError(f"evidence file not found: {source}")
        if db_path is not None:
            target = Path(db_path)
            if target.exists():
                raise InputError(
                    f"evidence index file already exists: {target}; "
                    "delete it or choose another path")
            target.parent.mkdir(parents=True, exist_ok=True)
            delete_on_close = False
        else:
            fd, name = tempfile.mkstemp(
                prefix="fieldlock-evidence-", suffix=".sqlite3",
                dir=str(temp_dir) if temp_dir is not None else None)
            os.close(fd)
            target = Path(name)
            target.unlink()  # let SQLite create it cleanly
            delete_on_close = True
        try:
            count = cls._build(source, target)
        except BaseException:
            cls._remove_files(target)
            raise
        return cls(target, count, delete_on_close=delete_on_close)

    @staticmethod
    def _remove_files(db_path: Path) -> None:
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(str(db_path) + suffix).unlink(missing_ok=True)

    @staticmethod
    def _build(source: Path, target: Path) -> int:
        conn = sqlite3.connect(str(target))
        try:
            # The index is derived data, rebuilt every run, so trade
            # crash durability for build speed. A crash can only lose
            # the throwaway index, never the source evidence file.
            # (MEMORY, not OFF: batch savepoints below need rollback
            # to work so duplicate IDs are caught and named.)
            conn.execute("PRAGMA journal_mode=MEMORY")
            conn.execute("PRAGMA synchronous=OFF")
            conn.execute(
                "CREATE TABLE evidence ("
                " seq INTEGER NOT NULL,"
                " evidence_id TEXT PRIMARY KEY,"
                " record_id TEXT,"
                " payload TEXT NOT NULL)")
            batch: list[tuple[int, int, str, str | None, str]] = []
            seq = 0

            def flush() -> None:
                if not batch:
                    return
                # A savepoint per batch: rolling back a failed batch
                # must not undo earlier batches, or a duplicate of an
                # early ID would slip through.
                conn.execute("SAVEPOINT evidence_batch")
                try:
                    conn.executemany(
                        "INSERT INTO evidence (seq, evidence_id, record_id,"
                        " payload) VALUES (?, ?, ?, ?)",
                        [(s, eid, rid, payload)
                         for _ln, s, eid, rid, payload in batch])
                    conn.execute("RELEASE evidence_batch")
                except sqlite3.IntegrityError:
                    conn.execute("ROLLBACK TO evidence_batch")
                    conn.execute("RELEASE evidence_batch")
                    # Re-insert one by one to name the duplicate line.
                    for lineno, s, eid, rid, payload in batch:
                        try:
                            conn.execute(
                                "INSERT INTO evidence (seq, evidence_id,"
                                " record_id, payload) VALUES (?, ?, ?, ?)",
                                (s, eid, rid, payload))
                        except sqlite3.IntegrityError as exc:
                            raise InputError(
                                f"{source}:{lineno}: duplicate evidence_id "
                                f"{eid!r}; each evidence_id must be unique"
                            ) from exc
                batch.clear()

            for lineno, raw in _iter_jsonl_numbered(source):
                try:
                    chunk = EvidenceChunk.model_validate(raw)
                except ValidationError as exc:
                    raise _invalid(source, lineno, exc) from exc
                batch.append((lineno, seq, chunk.evidence_id,
                              chunk.record_id, chunk.model_dump_json()))
                seq += 1
                if len(batch) >= _BATCH:
                    flush()
            flush()
            conn.execute(
                "CREATE INDEX evidence_by_record "
                "ON evidence (record_id, seq)")
            conn.commit()
            return seq
        finally:
            conn.close()

    # -- reading -----------------------------------------------------

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _connection(self) -> sqlite3.Connection:
        with self._lock:
            if self._closed:
                raise InputError("evidence index is closed")
        conn = getattr(self._local, "conn", None)
        if conn is None:
            uri = f"file:{quote(str(self._db_path))}?mode=ro"
            # Each connection is used only by the thread that made
            # it; check_same_thread=False only lets close() shut
            # worker connections down from the main thread after
            # the workers have finished.
            conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
            conn.execute("PRAGMA query_only=ON")
            self._local.conn = conn
            with self._lock:
                if self._closed:  # closed while connecting
                    conn.close()
                    raise InputError("evidence index is closed")
                self._connections.add(conn)
        return conn

    @staticmethod
    def _chunk(payload: str) -> EvidenceChunk:
        return EvidenceChunk.model_validate_json(payload)

    def get(self, evidence_id: str,
            default: EvidenceChunk | None = None) -> EvidenceChunk | None:
        row = self._connection().execute(
            "SELECT payload FROM evidence WHERE evidence_id = ?",
            (evidence_id,)).fetchone()
        return self._chunk(row[0]) if row else default

    def require(self, evidence_id: str) -> EvidenceChunk:
        chunk = self.get(evidence_id)
        if chunk is None:
            raise _missing(evidence_id)
        return chunk

    def get_many(self, evidence_ids: Iterable[str]) -> list[EvidenceChunk]:
        ids = list(evidence_ids)
        if not ids:
            return []
        found: dict[str, EvidenceChunk] = {}
        conn = self._connection()
        unique = list(dict.fromkeys(ids))
        # Chunk the IN list to stay under SQLite's variable limit.
        for start in range(0, len(unique), 500):
            part = unique[start:start + 500]
            marks = ",".join("?" * len(part))
            for eid, payload in conn.execute(
                    f"SELECT evidence_id, payload FROM evidence "
                    f"WHERE evidence_id IN ({marks})", part):
                found[eid] = self._chunk(payload)
        # Requested order, repeats kept, missing IDs skipped.
        return [found[eid] for eid in ids if eid in found]

    def for_record(self, record_id: str) -> list[EvidenceChunk]:
        rows = self._connection().execute(
            "SELECT payload FROM evidence WHERE record_id = ? "
            "ORDER BY seq", (record_id,)).fetchall()
        return [self._chunk(payload) for (payload,) in rows]

    def __contains__(self, evidence_id: object) -> bool:
        if not isinstance(evidence_id, str):
            return False
        row = self._connection().execute(
            "SELECT 1 FROM evidence WHERE evidence_id = ?",
            (evidence_id,)).fetchone()
        return row is not None

    def __len__(self) -> int:
        return self._count

    def __iter__(self) -> Iterator[str]:
        rows = self._connection().execute(
            "SELECT evidence_id FROM evidence ORDER BY seq").fetchall()
        return iter([row[0] for row in rows])

    # -- closing -----------------------------------------------------

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            connections = list(self._connections)
            self._connections.clear()
        for conn in connections:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        self._local.conn = None
        if self._delete_on_close:
            self._remove_files(self._db_path)

    def __enter__(self) -> "SqliteEvidenceIndex":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def open_evidence(path: str | Path | None) -> EvidenceStore:
    """Open file evidence as a disk index; no file means no evidence.

    This is what the runner uses. The caller must ``close()`` the
    store (or use it as a context manager) so the temporary index
    file is deleted.
    """
    if path is None:
        return InMemoryEvidence()
    return SqliteEvidenceIndex.from_jsonl(path)


def load_evidence(path: str | Path | None,
                  max_chars: int | None = None) -> dict[str, EvidenceChunk]:
    """Load all evidence into a dict. Tiny/demo inputs only.

    Kept for compatibility; the runner no longer uses it. When
    ``max_chars`` is given, the old demo-scale guard still applies:
    total evidence text over ``max_chars * 100`` is refused.
    Duplicate IDs are an error (see module docstring).
    """
    evidence: dict[str, EvidenceChunk] = {}
    if path is None:
        return evidence
    total = 0
    for lineno, raw in _iter_jsonl_numbered(path):
        try:
            chunk = EvidenceChunk.model_validate(raw)
        except ValidationError as exc:
            raise _invalid(path, lineno, exc) from exc
        if chunk.evidence_id in evidence:
            raise InputError(
                f"{path}:{lineno}: duplicate evidence_id "
                f"{chunk.evidence_id!r}; each evidence_id must be unique")
        total += len(chunk.text)
        if max_chars is not None and total > max_chars * 100:
            raise GuardrailError("evidence corpus exceeds demo-scale in-memory limit")
        evidence[chunk.evidence_id] = chunk
    return evidence
