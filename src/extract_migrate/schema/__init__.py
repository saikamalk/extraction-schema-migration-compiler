"""Form designs (schemas): load them, list their boxes, compare two forms.

Simple words: a schema is a form design. A field is one box on the form.
This package finds what changed between the old form and the new form.
It never changes records.
"""

from .diff import SchemaChange, diff_models, diff_snapshots
from .loading import load_model
from .snapshot import (
    FieldSchema,
    SchemaSnapshot,
    annotation_descriptor,
    child_model,
    field_info_at_path,
    snapshot_model,
)

__all__ = [
    "FieldSchema",
    "SchemaChange",
    "SchemaSnapshot",
    "annotation_descriptor",
    "child_model",
    "diff_models",
    "diff_snapshots",
    "field_info_at_path",
    "load_model",
    "snapshot_model",
]
