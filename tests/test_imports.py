"""New package paths work, and old flat import paths still work."""

import extract_migrate
from extract_migrate.cli import main as cli_main
from extract_migrate.core import sha256_hex
from extract_migrate.demo import GraphExtractionV1, run_demo
from extract_migrate.engine import migrate_record, run_migration
from extract_migrate.extraction import EvidenceChunk, FakeExtractor
from extract_migrate.planning import MigrationPlan, get_transform
from extract_migrate.schema import diff_models, snapshot_model
from extract_migrate.verification import run_benchmark, verify_outputs


def test_new_package_imports():
    for obj in (
        sha256_hex, diff_models, snapshot_model, MigrationPlan, get_transform,
        EvidenceChunk, FakeExtractor, migrate_record, run_migration,
        verify_outputs, run_benchmark, run_demo, GraphExtractionV1, cli_main,
    ):
        assert obj is not None
    assert extract_migrate.MigrationPlan is MigrationPlan


def test_old_flat_imports_still_work_and_are_the_same_objects():
    from extract_migrate import benchmark as old_benchmark
    from extract_migrate import canonical as old_canonical
    from extract_migrate import errors as old_errors
    from extract_migrate import paths as old_paths
    from extract_migrate import plan as old_plan
    from extract_migrate import transforms as old_transforms
    from extract_migrate import verify as old_verify
    from extract_migrate.core import errors as new_errors
    from extract_migrate.planning import plan as new_plan

    assert old_plan.MigrationPlan is new_plan.MigrationPlan
    assert old_errors.PlanError is new_errors.PlanError
    assert old_canonical.sha256_hex is sha256_hex
    assert old_transforms.get_transform is get_transform
    assert old_verify.verify_outputs is verify_outputs
    assert old_benchmark.run_benchmark is run_benchmark
    assert old_paths.get_path({"a": {"b": 1}}, "a.b") == 1
