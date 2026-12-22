"""Check extractor answers before they are used.

Purpose: make sure each new value fits the new form's rules, the extractor only answered the boxes it was asked about, and every answer cites real evidence.

What it does NOT do: it does not judge if an answer is true; it checks shape, rules, and citations only.
"""
from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, TypeAdapter

from ..core.errors import UnsupportedSchemaError
from ..schema.snapshot import field_info_at_path
from .dates import is_date_like, normalize_date_value
from .types import PartialExtractionEnvelope


def validate_extracted_value(model: type[BaseModel], path: str, value: Any) -> Any:
    """Validate with the target annotation AND its FieldInfo constraints/metadata."""
    info = field_info_at_path(model, path)
    annotation = info.annotation
    if is_date_like(path, annotation, info.description):
        # Clear dates ("Jan. 15, 2018") become YYYY-MM-DD; ambiguous
        # ones are left untouched and judged by validation as-is.
        value = normalize_date_value(value)
    try:
        adapter = TypeAdapter(Annotated[annotation, info])  # type: ignore[valid-type]
    except Exception:
        adapter = TypeAdapter(annotation)  # type: ignore[arg-type]
    validated = adapter.validate_python(value)
    # Normalize enums/dates/models to JSON-shaped values for merging.
    return TypeAdapter(type(validated)).dump_python(validated, mode="json") if validated is not None else None


def check_envelope(
    envelope: PartialExtractionEnvelope,
    *,
    dirty_fields: list[str],
    supplied_evidence_ids: set[str],
    require_citations: bool = True,
) -> None:
    extra = sorted(set(envelope.fields) - set(dirty_fields))
    if extra:
        raise UnsupportedSchemaError(
            f"extractor returned fields outside the dirty-field allowlist: {extra}"
        )
    for path, field in envelope.fields.items():
        unknown = sorted(set(field.evidence_ids) - supplied_evidence_ids)
        if unknown:
            raise UnsupportedSchemaError(f"{path}: citation to unsupplied evidence {unknown}")
        if require_citations and not field.abstained and not field.evidence_ids:
            raise UnsupportedSchemaError(f"{path}: extracted value without an evidence citation")
