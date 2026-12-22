"""Field specs: exact allowed values reach the extractor."""
from typing import Literal

from pydantic import BaseModel, Field

from extract_migrate.extraction.specs import field_specs


class Event(BaseModel):
    event_type: Literal["earnings_call", "acquisition"]
    note: str | None = Field(default=None, description="Short note")


class Record(BaseModel):
    event: Event
    score: float = 0.0


def test_literal_allowed_values_and_descriptions():
    specs = field_specs(Record, ["event.event_type", "event.note", "score", "missing.path"])
    assert specs["event.event_type"] == "one of exactly: 'earnings_call', 'acquisition'"
    assert "null if not proven" in specs["event.note"]
    assert "Short note" in specs["event.note"]
    assert specs["score"] == "number"
    assert "null if not proven" in specs["missing.path"]
