"""Fake extractor: a test double, not an AI model.

Purpose: return fixed answers from a fixture file so demos and tests run offline, the same way every time. It proves the plumbing works: routing, citations, and leaving blank when there is no proof.

What it does NOT do: it is NOT evidence of AI quality, speed, token use, or cost saving.
"""
from __future__ import annotations

import threading
from typing import Any

from .types import ExtractedField, ExtractionRequest, PartialExtractionEnvelope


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
        self._lock = threading.Lock()
        self.requested_fields = 0

    def extract(self, request: ExtractionRequest) -> PartialExtractionEnvelope:
        with self._lock:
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
