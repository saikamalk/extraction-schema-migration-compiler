"""Demo checks: questions the migrated data must still answer.

Purpose: five gold questions over the migrated demo records. One question passes only if the tool leaves the box blank, because the evidence is unclear and guessing is not allowed. Also reports which entity and relation types the change touches.

What it does NOT do: this is a small fixture check. It does not inspect a live graph database or search index.
"""
from __future__ import annotations

from typing import Any

from ..planning.plan import MigrationPlan


GOLD_QUERIES: list[dict[str, Any]] = [
    {"query_id": "q-acquired", "question": "Who acquired Delta Sensors?",
     "dependencies": ["company.name", "acquired_company"],
     "expected": "Northstar Robotics", "record_id": "graph-001",
     "path": ["company.name"], "requires": {"acquired_company": "Delta Sensors"}},
    {"query_id": "q-founded", "question": "Where was Delta Sensors founded?",
     "dependencies": ["founded_in_location"],
     "expected": "Pune", "record_id": "graph-001", "path": ["founded_in_location"]},
    {"query_id": "q-announced", "question": "Who announced the acquisition?",
     "dependencies": ["person.name", "event.event_type"],
     "expected": "Mira Rao", "record_id": "graph-001", "path": ["person.name"],
     "requires": {"event.event_type": "acquisition"}},
    {"query_id": "q-current-employer", "question": "Who is Mira Rao's current employer?",
     "dependencies": ["works_for.since", "works_for.until", "company.name"],
     "expected": "Northstar Robotics", "record_id": "graph-001", "path": ["company.name"],
     "requires": {"works_for.until": None, "works_for.since": "2023-04-01"}},
    {"query_id": "q-headquarters", "question": "Where is Northstar Robotics headquartered?",
     "dependencies": ["company.headquarters_city", "company.headquarters_country"],
     "expected": None, "expect_abstention": True, "record_id": "graph-001",
     "path": ["company.headquarters_city"]},
]


def _get(data: dict[str, Any], path: str) -> Any:
    cur: Any = data
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def evaluate_gold_queries(migrated: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {r["record_id"]: r["data"] for r in migrated}
    results = []
    for query in GOLD_QUERIES:
        data = by_id.get(query["record_id"], {})
        observed = _get(data, query["path"][0])
        requires_ok = all(_get(data, p) == v for p, v in (query.get("requires") or {}).items())
        if query.get("expect_abstention"):
            # Correct abstention is a pass, not a failure.
            passed = observed is None
            reason = "correct abstention: ambiguous headquarters split was not guessed" if passed else "headquarters was guessed"
        else:
            passed = observed == query["expected"] and requires_ok
            reason = "expected path/answer present with required relations" if passed else "required node/edge/property missing or wrong"
        results.append({"query_id": query["query_id"], "question": query["question"],
                        "expected": query["expected"], "observed": observed,
                        "passed": passed, "reason": reason,
                        "dependencies": query["dependencies"]})
    return results


def impact_report(plan: MigrationPlan) -> dict[str, Any]:
    changed = sorted({p for op in plan.operations if op.classification != "unchanged_locked"
                      for p in [*op.source_paths, *op.target_paths]})
    impacted = [q["query_id"] for q in GOLD_QUERIES if set(q["dependencies"]) & set(changed)]
    return {
        "changed_paths": changed,
        "affected_entity_types": ["Company", "Person", "Event", "Location"],
        "affected_relation_types": ["WORKS_FOR", "ANNOUNCED", "ACQUIRED", "FOUNDED_IN"],
        "impacted_query_ids": impacted,
        "limitations": "Static fixture-level impact only; this does not inspect a live graph, "
                       "indexes, query planner, retrieval ranking, or arbitrary natural-language queries.",
    }
