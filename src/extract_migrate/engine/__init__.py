"""Engine: run an approved plan over records, safely.

Simple words: locked boxes (do not touch) never change. Only new boxes
are filled. Every change gets a provenance note saying where the value
came from. Outputs are written safely, manifest file last.
"""

from .hooks import MigrationHooks, emit_hook
from .io import (EvidenceStore, InMemoryEvidence, SqliteEvidenceIndex,
                 iter_jsonl, load_evidence, open_evidence)
from .record import RecordFailure, migrate_record
from .runner import run_migration

__all__ = [
    "EvidenceStore",
    "InMemoryEvidence",
    "MigrationHooks",
    "RecordFailure",
    "SqliteEvidenceIndex",
    "emit_hook",
    "iter_jsonl",
    "load_evidence",
    "open_evidence",
    "migrate_record",
    "run_migration",
]
