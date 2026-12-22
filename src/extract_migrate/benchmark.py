"""Old import path, kept working. New code should import from
``extract_migrate.verification.benchmark`` instead. This file only re-exports names;
the real code lives in the new package.
"""

from .verification.benchmark import ANNOTATION_RULES, BenchCompanyV1, BenchCompanyV2, BenchEventV1, BenchEventV2, BenchPerson, BenchRecordV1, BenchRecordV2, BenchWorksForV1, BenchWorksForV2, benchmark_plan, generate_dataset, run_benchmark, write_dataset

__all__ = ['ANNOTATION_RULES', 'BenchCompanyV1', 'BenchCompanyV2', 'BenchEventV1', 'BenchEventV2', 'BenchPerson', 'BenchRecordV1', 'BenchRecordV2', 'BenchWorksForV1', 'BenchWorksForV2', 'benchmark_plan', 'generate_dataset', 'run_benchmark', 'write_dataset']
