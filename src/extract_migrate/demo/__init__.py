"""Demo: a small made-up example that runs fully offline.

Simple words: fictional companies and people, a fake extractor, and five
gold questions. One question passes only if the tool leaves a box blank
instead of guessing.
"""

from .fixture import DEMO_EVIDENCE, DEMO_FIXTURES, DEMO_RECORDS
from .gold import GOLD_QUERIES, evaluate_gold_queries, impact_report
from .runner import demo_plan, run_demo
from .schemas import GraphExtractionV1, GraphExtractionV2

__all__ = [
    "DEMO_EVIDENCE",
    "DEMO_FIXTURES",
    "DEMO_RECORDS",
    "GOLD_QUERIES",
    "GraphExtractionV1",
    "GraphExtractionV2",
    "demo_plan",
    "evaluate_gold_queries",
    "impact_report",
    "run_demo",
]
