"""Extraction: fill only the new boxes, from the original document.

Simple words: evidence is pieces of the original document. An extractor
fills new boxes from evidence, cites the evidence, or leaves the box blank
when there is no proof. Today the only extractor is a fake one for offline
tests. A real AI model can plug in later through the same shape.
"""

from .fake import FakeExtractor
from .types import (
    EvidenceChunk,
    ExtractedField,
    ExtractionRequest,
    Extractor,
    PartialExtractionEnvelope,
)
from .validation import check_envelope, validate_extracted_value

__all__ = [
    "EvidenceChunk",
    "ExtractedField",
    "ExtractionRequest",
    "Extractor",
    "FakeExtractor",
    "PartialExtractionEnvelope",
    "check_envelope",
    "validate_extracted_value",
]
