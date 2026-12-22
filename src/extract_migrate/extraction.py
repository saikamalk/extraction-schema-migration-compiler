from __future__ import annotations

from typing import Annotated, Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .errors import UnsupportedSchemaError
from .schema import field_info_at_path


class EvidenceChunk(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence_id: str
    record_id: str | None = None
    document_id: str | None = None
    text: str
    source_hash: str | None = None
    start_offset: int | None = None
    end_offset: int | None = None


class ExtractedField(BaseModel):
    """One transport envelope per dirty field; value is validated separately."""

    model_config = ConfigDict(extra="forbid")
    value: Any = None
    evidence_ids: list[str] = Field(default_factory=list)
    abstained: bool = False
    abstention_reason: str | None = None


class PartialExtractionEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fields: dict[str, ExtractedField]


class ExtractionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    record_id: str
    dirty_fields: list[str]
    evidence: list[EvidenceChunk]
    prompt_version: str = "partial-extract-v1"


class Extractor(Protocol):
    name: str

    def extract(self, request: ExtractionRequest) -> PartialExtractionEnvelope: ...


class FakeExtractor:
    """Deterministic, fixture-driven extractor for offline demos and tests.

    Fixtures map ``record_id -> field_path -> ExtractedField`` (or plain dict).
    It proves routing/citation/abstention plumbing only; it is not evidence of
    LLM semantic quality, latency, token use, or cost savings.
    """

    name = "fake-extractor"

    def __init__(self, fixtures: dict[str, dict[str, Any]] | None = None):
        self.fixtures = fixtures or {}
        self.calls = 0
        self.requested_fields = 0

    def extract(self, request: ExtractionRequest) -> PartialExtractionEnvelope:
        self.calls += 1
        self.requested_fields += len(request.dirty_fields)
        record_fixture = self.fixtures.get(request.record_id, {})
        fields: dict[str, ExtractedField] = {}
        for path in request.dirty_fields:
            raw = record_fixture.get(path)
            if raw is None:
                fields[path] = ExtractedField(
                    abstained=True, abstention_reason="no supporting evidence in fixture"
                )
            elif isinstance(raw, ExtractedField):
                fields[path] = raw
            else:
                fields[path] = ExtractedField.model_validate(raw)
        return PartialExtractionEnvelope(fields=fields)


def validate_extracted_value(model: type[BaseModel], path: str, value: Any) -> Any:
    """Validate with the target annotation AND its FieldInfo constraints/metadata."""
    info = field_info_at_path(model, path)
    annotation = info.annotation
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
