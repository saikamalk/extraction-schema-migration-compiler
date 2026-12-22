"""Demo data: made-up records, evidence, and fixed answers.

Purpose: three fictional records, their original document pieces, and the fixed answers the fake extractor returns.

What it does NOT do: no real people, companies, or documents are used.
"""
from __future__ import annotations

from typing import Any


DEMO_RECORDS: list[dict[str, Any]] = [
    {
        "record_id": "graph-001", "schema_version": "GraphExtractionV1",
        "data": {
            "company": {"name": "Northstar Robotics", "headquarters": "Pune, India"},
            "person": {"name": "Mira Rao", "title": "CEO"},
            "event": {"event_type": "acquisition announcement", "date": "2025-03-14"},
            "works_for": {"role": "CEO"},
            "acquired_company": "Delta Sensors",
        },
        "evidence_ids": ["ev-001"],
        "manifest": {"schema_version": "GraphExtractionV1", "prompt_version": "extract-v3",
                     "model_id": "synthetic-fixture", "source_hash": "sha256:demo-source-1"},
    },
    {
        "record_id": "graph-002", "schema_version": "GraphExtractionV1",
        "data": {
            "company": {"name": "Delta Sensors", "headquarters": None},
            "person": {"name": "Mira Rao", "title": "Engineer"},
            "event": {"event_type": "earnings call", "date": "2024-11-02"},
            "works_for": {"role": "Engineer"},
            "acquired_company": None,
        },
        "evidence_ids": ["ev-002"],
        "manifest": {"schema_version": "GraphExtractionV1", "prompt_version": "extract-v3",
                     "model_id": "synthetic-fixture", "source_hash": "sha256:demo-source-2"},
    },
    {
        "record_id": "graph-003", "schema_version": "GraphExtractionV1",
        "data": {
            "company": {"name": "Atlas Systems", "headquarters": "Austin"},
            "person": {"name": "Jon Park", "title": "CTO"},
            "event": {"event_type": "leadership change", "date": "2025-01-20"},
            "works_for": {"role": "CTO"},
            "acquired_company": None,
        },
        "evidence_ids": ["ev-003"],
        "manifest": {"schema_version": "GraphExtractionV1", "prompt_version": "extract-v3",
                     "model_id": "synthetic-fixture", "source_hash": "sha256:demo-source-3"},
    },
]

DEMO_EVIDENCE: list[dict[str, Any]] = [
    {"evidence_id": "ev-001", "record_id": "graph-001", "document_id": "synthetic-call-1",
     "text": "Mira Rao, CEO of Northstar Robotics since 2023-04-01 and still in role, announced that Northstar Robotics acquired Delta Sensors. Delta Sensors was founded in Pune.",
     "source_hash": "sha256:demo-source-1"},
    {"evidence_id": "ev-002", "record_id": "graph-002", "document_id": "synthetic-call-2",
     "text": "Mira Rao worked at Delta Sensors from 2019-06-01 until 2023-03-31. Delta Sensors was founded in Pune.",
     "source_hash": "sha256:demo-source-2"},
    {"evidence_id": "ev-003", "record_id": "graph-003", "document_id": "synthetic-call-3",
     "text": "Jon Park became CTO of Atlas Systems. No founding location or employment dates were stated.",
     "source_hash": "sha256:demo-source-3"},
]

DEMO_FIXTURES: dict[str, dict[str, Any]] = {
    "graph-001": {
        "works_for.since": {"value": "2023-04-01", "evidence_ids": ["ev-001"]},
        "works_for.until": {"value": None, "evidence_ids": ["ev-001"]},
        "founded_in_location": {"value": "Pune", "evidence_ids": ["ev-001"]},
    },
    "graph-002": {
        "works_for.since": {"value": "2019-06-01", "evidence_ids": ["ev-002"]},
        "works_for.until": {"value": "2023-03-31", "evidence_ids": ["ev-002"]},
        "founded_in_location": {"value": "Pune", "evidence_ids": ["ev-002"]},
    },
    "graph-003": {},  # no evidence -> abstentions, never invented values
}
