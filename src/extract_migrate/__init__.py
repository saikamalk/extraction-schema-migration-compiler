"""Extraction Schema Migration Compiler.

Deterministic-first migration for versioned Pydantic extraction records:
conservative schema diff, human-approved fingerprinted plans, named transforms,
source-backed partial re-extraction, locked-value lineage, provenance and
offline verification. See README for honest prior-art positioning.
"""
from .plan import MigrationPlan, load_plan, plan_from_diff, validate_plan
from .schema import diff_models, snapshot_model

__version__ = "0.1.0"
__all__ = ["MigrationPlan", "load_plan", "plan_from_diff", "validate_plan",
           "diff_models", "snapshot_model", "__version__"]
