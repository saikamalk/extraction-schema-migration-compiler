"""Date boxes: exact ISO format in specs, safe normalisation."""
import datetime

from pydantic import BaseModel, Field

from extract_migrate.extraction.dates import is_date_like, normalize_date_value
from extract_migrate.extraction.specs import field_specs
from extract_migrate.extraction.validation import validate_extracted_value


class WorksFor(BaseModel):
    since: str | None = Field(default=None, description="Employment start")
    role: str | None = None


class Record(BaseModel):
    event_date: str | None = None
    joined_on: datetime.date | None = None
    note: str | None = Field(default=None, description="Short note")
    works_for: WorksFor


def test_spec_hint_for_date_like_fields_only():
    specs = field_specs(
        Record, ["event_date", "joined_on", "works_for.since", "note",
                 "works_for.role"])
    for path in ("event_date", "joined_on", "works_for.since"):
        assert "YYYY-MM-DD" in specs[path], path
        assert "2018-01-15" in specs[path], path
    assert "YYYY-MM-DD" not in specs["note"]
    assert "YYYY-MM-DD" not in specs["works_for.role"]


def test_is_date_like_by_type_name_and_description():
    assert is_date_like("anything", datetime.date | None)
    assert is_date_like("event.date", str | None)
    assert is_date_like("works_for.until", str | None)
    assert is_date_like("start", str | None, "Start date stated in evidence")
    assert not is_date_like("company.name", str)
    assert not is_date_like("score", float)


def test_clear_dates_normalise_to_iso():
    cases = {
        "2018-01-15": "2018-01-15",
        "15 January 2018": "2018-01-15",
        "Jan. 15, 2018": "2018-01-15",
        "Jan 15, 2018": "2018-01-15",
        "January 15th, 2018": "2018-01-15",
        "2018/01/15": "2018-01-15",
        "15/01/2018": "2018-01-15",   # day > 12: unambiguous
        "01/15/2018": "2018-01-15",   # month-first, day > 12
        "2018-01-15T09:30:00": "2018-01-15",
    }
    for raw, expected in cases.items():
        assert normalize_date_value(raw) == expected, raw


def test_ambiguous_or_unparseable_dates_are_never_guessed():
    for raw in ("01/02/2018", "02-01-2018", "next Tuesday", "2018-13-40",
                "sometime in 2018", ""):
        assert normalize_date_value(raw) == raw, raw
    assert normalize_date_value(None) is None
    assert normalize_date_value(20180115) == 20180115


def test_validation_normalises_date_fields_not_other_fields():
    assert validate_extracted_value(
        Record, "works_for.since", "Jan. 15, 2018") == "2018-01-15"
    assert validate_extracted_value(
        Record, "event_date", "01/02/2018") == "01/02/2018"
    # A non-date text box keeps the model's words exactly.
    assert validate_extracted_value(
        Record, "note", "Jan. 15, 2018") == "Jan. 15, 2018"
