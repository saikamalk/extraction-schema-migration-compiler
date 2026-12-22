"""Extraction types: the request and answer shapes.

Purpose: define evidence (pieces of the original document), the request sent to an extractor, and the answer envelope. An extractor is anything that can fill new boxes from evidence: today a fake one for tests, later a real AI model.

What it does NOT do: it contains no AI model and makes no calls.
"""
from __future__ import annotations

from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field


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
    field_specs: dict[str, str] = Field(default_factory=dict)
    evidence: list[EvidenceChunk]
    prompt_version: str = "partial-extract-v1"


class Extractor(Protocol):
    name: str

    def extract(self, request: ExtractionRequest) -> PartialExtractionEnvelope: ...
