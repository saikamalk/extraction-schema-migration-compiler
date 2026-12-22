"""Extraction: fill only the new boxes, from the original document.

Simple words: evidence is pieces of the original document. An extractor
fills new boxes from evidence, cites the evidence, or leaves the box blank
when there is no proof. Today the only extractor is a fake one for offline
tests. OpenAI and Azure OpenAI plug in through the same shape
(see providers.py); keys come from environment variables only.
"""

from .dates import is_date_like, normalize_date_value
from .fake import FakeExtractor
from .providers import AzureOpenAIExtractor, OpenAIExtractor, ProviderUsage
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
    "AzureOpenAIExtractor",
    "OpenAIExtractor",
    "ProviderUsage",
    "PartialExtractionEnvelope",
    "check_envelope",
    "is_date_like",
    "normalize_date_value",
    "validate_extracted_value",
]
