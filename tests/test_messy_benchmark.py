"""Messy-document generation: deterministic, facts kept, blanks unstated."""
import importlib.util
import re
from pathlib import Path

from extract_migrate.verification.benchmark import generate_dataset

_spec = importlib.util.spec_from_file_location(
    "real_benchmark", Path(__file__).parents[1] / "scripts" / "real_benchmark.py")
rb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rb)


def test_messy_documents_deterministic_and_keep_facts():
    dataset = generate_dataset()
    first = rb.with_messy_documents(dataset)
    second = rb.with_messy_documents(dataset)
    assert [e["text"] for e in first["evidence"]] == \
        [e["text"] for e in second["evidence"]]
    assert len(first["evidence"]) == 60
    for record, chunk in zip(dataset["records"], first["evidence"]):
        text = chunk["text"]
        assert record["data"]["company"]["name"] in text
        assert record["data"]["person"]["name"] in text
        # Headquarters split stays unstated, so abstention stays correct.
        assert "headquarters" not in text.lower()
        # Mess is present: chatter/distractor and paragraph structure.
        assert "\n\n" in text
        assert re.search(r"\b9\d\d\b", text)  # distractor entity number
