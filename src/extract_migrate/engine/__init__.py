"""Engine: run an approved plan over records, safely.

Simple words: locked boxes (do not touch) never change. Only new boxes
are filled. Every change gets a provenance note saying where the value
came from. Outputs are written safely, manifest file last.
"""

from .io import iter_jsonl, load_evidence
from .record import RecordFailure, migrate_record
from .runner import run_migration

__all__ = [
    "RecordFailure",
    "iter_jsonl",
    "load_evidence",
    "migrate_record",
    "run_migration",
]
