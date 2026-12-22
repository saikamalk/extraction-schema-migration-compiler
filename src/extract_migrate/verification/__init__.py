"""Verification: check outputs, and count requested boxes offline.

Simple words: checks re-read finished outputs and report problems.
The benchmark counts how many boxes each approach asks the extractor
for. Those counts are workflow numbers only, not quality or cost proof.
"""

from .benchmark import (
    ANNOTATION_RULES,
    BenchRecordV1,
    BenchRecordV2,
    benchmark_plan,
    generate_dataset,
    run_benchmark,
    write_dataset,
)
from .checks import verify_outputs

__all__ = [
    "ANNOTATION_RULES",
    "BenchRecordV1",
    "BenchRecordV2",
    "benchmark_plan",
    "generate_dataset",
    "run_benchmark",
    "verify_outputs",
    "write_dataset",
]
