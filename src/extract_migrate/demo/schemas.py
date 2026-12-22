"""Demo form designs: old and new.

Purpose: the made-up company/person/event forms used by the offline demo. All names are fictional.

What it does NOT do: these are example shapes only; real users bring their own forms.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class CompanyV1(BaseModel):
    name: str
    headquarters: str | None = None


class CompanyV2(BaseModel):
    name: str  # locked; no rename in the demo fixture
    headquarters_city: str | None = None
    headquarters_country: str | None = None


class PersonV1(BaseModel):
    name: str
    title: str | None = None


class PersonV2(BaseModel):
    # No current_employer field: employment lives on the WORKS_FOR relation,
    # so there is no denormalized duplicate to keep consistent.
    name: str
    title: str | None = None


class EventV1(BaseModel):
    event_type: str
    date: str | None = None


class EventV2(BaseModel):
    event_type: Literal["earnings_call", "acquisition", "leadership_change"]
    date: str | None = None


class WorksForV1(BaseModel):
    role: str | None = None


class WorksForV2(BaseModel):
    role: str | None = None
    since: str | None = Field(default=None, description="Employment start date as stated in source evidence")
    until: str | None = Field(default=None, description="Employment end date; null means current only when source explicitly supports it")


class GraphExtractionV1(BaseModel):
    company: CompanyV1
    person: PersonV1
    event: EventV1
    works_for: WorksForV1
    acquired_company: str | None = None


class GraphExtractionV2(BaseModel):
    company: CompanyV2
    person: PersonV2
    event: EventV2
    works_for: WorksForV2
    acquired_company: str | None = None  # ACQUIRED relation is kept in v2
    founded_in_location: str | None = Field(
        default=None, description="FOUNDED_IN target location, only where evidence states founding location")
