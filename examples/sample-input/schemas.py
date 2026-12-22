"""Sample form designs you can copy and edit.

Old form: company, person, job title.
New form: same boxes, plus two new boxes —
founded_city and working_since. FieldLock locks the old boxes
and fills only the two new ones from the document text.
"""
from pydantic import BaseModel


class RecordV1(BaseModel):
    company: str
    person: str
    job_title: str


class RecordV2(BaseModel):
    company: str
    person: str
    job_title: str
    founded_city: str | None = None
    working_since: int | None = None
