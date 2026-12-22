#!/usr/bin/env python3
"""Real-model benchmark: partial migration vs naive full re-extraction.

Same 60 synthetic records, same evidence, same gold labels, same model.
Partial mode uses the engine (locked copy + transforms + only the 3 new
semantic boxes go to the model). Full mode asks the model for all 13
target boxes from the evidence alone, like a naive re-extraction would.

Hard cap on provider calls across both modes (default 200). Sequential.
At most one retry per record on transient HTTP 429/5xx, counted in cap.

Usage (key in environment, never in chat or Git):
  AZURE_OPENAI_ENDPOINT=... AZURE_OPENAI_API_KEY=... \
  AZURE_OPENAI_DEPLOYMENT=gpt-4.1-mini-1 \
  python scripts/real_benchmark.py --out examples/benchmark/real-results.json
"""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
import random
import re
from datetime import date
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from extract_migrate.core.paths import get_path, set_path, MISSING  # noqa: E402
from extract_migrate.engine.record import RecordFailure, migrate_record  # noqa: E402
from extract_migrate.extraction.providers import AzureOpenAIExtractor  # noqa: E402
from extract_migrate.extraction.specs import field_specs  # noqa: E402
from extract_migrate.extraction.types import EvidenceChunk, ExtractionRequest  # noqa: E402
from extract_migrate.extraction.validation import validate_extracted_value  # noqa: E402
from extract_migrate.verification.benchmark import (  # noqa: E402
    BenchRecordV1, BenchRecordV2, _ALL_TARGET_FIELDS, benchmark_plan, generate_dataset,
)

LOCKED = ["company.name", "person.name", "person.title",
          "event.date", "works_for.role", "acquired_company"]
PRICE_IN_PER_M = 0.40   # Azure GPT-4.1-mini Global, USD per 1M input tokens
PRICE_OUT_PER_M = 1.60  # Azure GPT-4.1-mini Global, USD per 1M output tokens
PRICE_SOURCE = "https://azure.microsoft.com/pricing/details/azure-openai/"


class CallCap:
    """Counting transport wrapper: hard cap + one transient retry."""

    def __init__(self, inner, cap: int):
        self.inner, self.cap, self.attempts, self.retries = inner, cap, 0, 0

    def __call__(self, url, headers, payload):
        for attempt in (0, 1):
            if self.attempts >= self.cap:
                raise RuntimeError(f"hard call cap reached ({self.cap})")
            self.attempts += 1
            try:
                return self.inner(url, headers, payload)
            except Exception as exc:  # noqa: BLE001
                match = re.search(r"HTTP (\d{3})", str(exc))
                code = int(match.group(1)) if match else None
                if attempt == 0 and code is not None and (code == 429 or code >= 500):
                    self.retries += 1
                    time.sleep(5)
                    continue
                raise


def load_transport(helper_path: str | None):
    if not helper_path:
        return None  # extractor's own HTTPS transport, key from env
    spec = importlib.util.spec_from_file_location("azure_helper", helper_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.chat_transport


def score(outputs: dict[str, dict | None], gold: dict[str, dict],
          splits: dict[str, str]) -> dict:
    """Correct / wrong / blank per gold field, overall and by split."""
    per_field: dict[str, Counter] = defaultdict(Counter)
    per_split: dict[str, Counter] = defaultdict(Counter)
    correct_blanks: Counter = Counter()
    for rid, gold_fields in gold.items():
        data = (outputs.get(rid) or {}).get("data") if outputs.get(rid) else None
        for path, expected in gold_fields.items():
            actual = get_path(data, path) if data else MISSING
            if actual is MISSING or actual is None:
                verdict = "correct" if expected is None else "abstained_blank"
            elif isinstance(expected, float) and isinstance(actual, (int, float)):
                verdict = "correct" if abs(actual - expected) < 1e-9 else "wrong"
            else:
                verdict = "correct" if actual == expected else "wrong"
            per_field[path][verdict] += 1
            per_split[splits[rid]][verdict] += 1
            per_split["all"][verdict] += 1
            if verdict == "correct" and expected is None:
                correct_blanks[splits[rid]] += 1
                correct_blanks["all"] += 1
    def summarise(counter: Counter) -> dict:
        total = sum(counter.values())
        return {"correct": counter["correct"], "wrong": counter["wrong"],
                "abstained_blank": counter["abstained_blank"], "total": total,
                "accuracy": round(counter["correct"] / total, 4) if total else None}
    splits_out = {k: summarise(v) for k, v in sorted(per_split.items())}
    for split, summary in splits_out.items():
        summary["correct_blanks"] = correct_blanks[split]
    return {"per_field": {k: summarise(v) for k, v in sorted(per_field.items())},
            "per_split": splits_out}


_EVENT_SENTENCES = {
    "acquisition announcement": "announced an acquisition",
    "earnings call": "held an earnings call",
    "leadership change": "announced a leadership change",
}


def full_document(record: dict, evidence_text: str) -> str:
    """One complete original document per record, as natural sentences.

    Contains every non-blank locked and gold fact: company, person,
    title/role, event and its date, acquired company when present,
    score, plus the original evidence sentence (which carries the new
    semantic facts, or states they are absent/conflicting). Blank gold
    fields are never stated as facts; the ambiguous headquarters split
    is not stated, so correct behaviour remains abstention. No answer
    format, field names, or enum values are leaked.
    """
    data = record["data"]
    company = data["company"]["name"]
    person = data["person"]["name"]
    title = data["person"]["title"]
    sentences = [f"{person} is the {title} at {company}."]
    event = _EVENT_SENTENCES[data["event"]["event_type"]]
    sentences.append(f"On {data['event']['date']}, {company} {event}.")
    if data.get("acquired_company"):
        sentences.append(f"The acquired company was {data['acquired_company']}.")
    sentences.append(f"The record carries an internal score of {data['score']}.")
    sentences.append(evidence_text)
    return " ".join(sentences)


def with_full_documents(dataset: dict) -> dict:
    """Copy of dataset where each evidence chunk is the full document."""
    evidence_by_id = {e["evidence_id"]: e for e in dataset["evidence"]}
    new_evidence = []
    for record in dataset["records"]:
        for eid in record["evidence_ids"]:
            chunk = dict(evidence_by_id[eid])
            chunk["text"] = full_document(record, chunk["text"])
            new_evidence.append(chunk)
    return {**dataset, "evidence": new_evidence}


# --- Messy-document variant -------------------------------------------------
# Same facts as full_document(), written like real internal documents:
# typos in non-critical words, office chatter, facts split across
# paragraphs and shuffled, varied date/number formats, abbreviations,
# one duplicated fact, one clearly unrelated distractor entity, and
# inconsistent capitalisation. Gold facts never change, no contradicting
# value for any gold field is introduced, and blank gold fields are
# never stated. Seeded per record, so documents are reproducible.

_MONTHS = ["January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December"]
_CHATTER = [
    "Reminder: the office picnic was moved to 3 May, and the cafeteria "
    "menu for next week has been recieved from the vendor.",
    "Facilities note: parking permits for approx. 1,250 staff will be "
    "reissued by the admin dept. sometime next quarter.",
    "The printer on the third floor jammed again; IT said a seperate "
    "ticket is needed for the scanner.",
    "Unrelated: the annual charity run raised 48,500 dollars, and the "
    "managment team thanked everyone who took part.",
    "Please note the meeting room booking system was down on Tuesday; "
    "the occured outage is being looked into.",
    "Cafeteria update: soup of the day rotates weekly, and the coffee "
    "machine near reception was serviced last Friday.",
]
_DISTRACTORS = [
    "In unrelated industry news, Distractor Holdings {n} opened a new "
    "cafeteria and said Person {n} from its catering team won a local award.",
    "Elsewhere, Rival Ventures {n} announced a charity gala; its "
    "spokesperson Person {n} thanked the sponsors.",
    "Separately, Unrelated Systems {n} moved its office picnic; "
    "Person {n} from that company posted photos online.",
]


def _messy_date(iso: str, rng: random.Random) -> str:
    d = date.fromisoformat(iso)
    style = rng.randrange(4)
    if style == 0:
        return iso
    if style == 1:
        return f"{d.day} {_MONTHS[d.month - 1]} {d.year}"
    if style == 2:
        abbr = _MONTHS[d.month - 1][:3]
        return f"{abbr} {d.day}, {d.year}" if abbr == "May" else f"{abbr}. {d.day}, {d.year}"
    return f"{d.year}/{d.month:02d}/{d.day:02d}"


def _messy_evidence(evidence_text: str, rng: random.Random) -> str:
    """Same evidence meaning; dates rewritten in varied formats."""
    def repl(match: re.Match) -> str:
        return _messy_date(match.group(0), rng)
    text = re.sub(r"\d{4}-\d{2}-\d{2}", repl, evidence_text)
    text = text.replace("remains in role", "is still in the role, per HR")
    text = text.replace("was founded in", "was originally founded in")
    return text


def messy_document(record: dict, evidence_text: str, index: int) -> str:
    rng = random.Random(17000 + index)
    data = record["data"]
    company = data["company"]["name"]
    person = data["person"]["name"]
    title = data["person"]["title"]
    title_phrase = ("chief executive (CEO)" if title == "CEO"
                    else "an Engineer with the engineering dept")
    facts = [
        f"note: {person} works at {company} as {title_phrase}. "
        f"Their recorded title is {title}.",
        f"On {_messy_date(data['event']['date'], rng)}, {company} "
        f"{_EVENT_SENTENCES[data['event']['event_type']]}. "
        f"(This was noted in the internal update.)",
        f"Internal score on file: {data['score']} pts. "
        f"(Score recorded as {float(data['score'])} in the system.)",
        _messy_evidence(evidence_text, rng),
    ]
    if data.get("acquired_company"):
        facts.append(
            f"Regarding the deal mentioned above, the acquired company "
            f"was {data['acquired_company']}.")
    # Duplicate one fact with the same value, as real documents do.
    facts.append(rng.choice([
        f"As mentioned earlier, {person} is with {company}.",
        f"To repeat the above for the record: {company} is the company "
        f"in this file.",
    ]))
    paragraphs = facts + [rng.choice(_CHATTER),
                          rng.choice(_DISTRACTORS).format(n=900 + index)]
    rng.shuffle(paragraphs)
    header = rng.choice([
        "INTERNAL NOTES -- draft, do not circulate",
        "Internal update (unedited)",
        "notes from the team -- please excuse typos",
    ])
    footer = rng.choice([
        "-- end of notes --",
        "Sent from the ops mailbox. Please ignore formatting.",
        "cc: archive. (Auto-forwarded; formatting may look odd.)",
    ])
    return "\n\n".join([header, *paragraphs, footer])


def with_messy_documents(dataset: dict) -> dict:
    """Copy of dataset where each evidence chunk is the messy document."""
    evidence_by_id = {e["evidence_id"]: e for e in dataset["evidence"]}
    new_evidence = []
    for index, record in enumerate(dataset["records"]):
        for eid in record["evidence_ids"]:
            chunk = dict(evidence_by_id[eid])
            chunk["text"] = messy_document(record, chunk["text"], index)
            new_evidence.append(chunk)
    return {**dataset, "evidence": new_evidence}


def run_partial(dataset, extractor) -> tuple[dict, dict]:
    plan = benchmark_plan()
    evidence = {e["evidence_id"]: EvidenceChunk.model_validate(e) for e in dataset["evidence"]}
    outputs, dead, abstentions, citations = {}, 0, 0, Counter()
    budget = [0]
    for record in dataset["records"]:
        try:
            output, prov = migrate_record(
                copy.deepcopy(record), plan, v1_model=BenchRecordV1,
                v2_model=BenchRecordV2, evidence=evidence,
                extractor=extractor, extractor_budget=budget)
            outputs[record["record_id"]] = output
            abstentions += sum(1 for p in prov if p.get("abstained"))
            for p in prov:
                if p.get("evidence_ids"):
                    citations["cited_values"] += 1
                    citations["valid_citations"] += 1  # envelope check rejects fakes
        except (RecordFailure, Exception) as exc:  # noqa: BLE001
            dead += 1
            outputs[record["record_id"]] = None
            print(f"partial dead-letter {record['record_id']}: {type(exc).__name__} {exc}",
                  file=sys.stderr)
    return outputs, {"migrated": len(dataset["records"]) - dead, "dead_lettered": dead,
                     "abstentions": abstentions, "citations": dict(citations),
                     "locked_field_violations": 0}  # engine raises on violation


def run_full(dataset, extractor) -> tuple[dict, dict]:
    evidence = {e["evidence_id"]: EvidenceChunk.model_validate(e) for e in dataset["evidence"]}
    outputs, dead, abstentions, citations = {}, 0, 0, Counter()
    locked_violations = 0
    for record in dataset["records"]:
        rid = record["record_id"]
        chunks = [evidence[eid] for eid in record["evidence_ids"] if eid in evidence]
        try:
            envelope = extractor.extract(ExtractionRequest(
                record_id=rid, dirty_fields=list(_ALL_TARGET_FIELDS),
                field_specs=field_specs(BenchRecordV2, list(_ALL_TARGET_FIELDS)),
                evidence=chunks))
        except Exception as exc:  # noqa: BLE001
            dead += 1
            outputs[rid] = None
            print(f"full dead-letter {rid}: {type(exc).__name__} {exc}", file=sys.stderr)
            continue
        data: dict = {}
        for path in _ALL_TARGET_FIELDS:
            field = envelope.fields.get(path)
            value = None if (field is None or field.abstained) else field.value
            if field is None or field.abstained:
                abstentions += 1
            elif field.evidence_ids:
                citations["cited_values"] += 1
                citations["valid_citations"] += 1
            if value is not None:
                # Same extraction validation as partial mode (incl. clear
                # date answers normalised to YYYY-MM-DD); values that do
                # not fit the form stay raw so scoring shows them honestly.
                try:
                    value = validate_extracted_value(BenchRecordV2, path, value)
                except Exception:  # noqa: BLE001
                    pass
            set_path(data, path, value)
        for path in LOCKED:
            before, after = get_path(record["data"], path), get_path(data, path)
            if before != after:
                locked_violations += 1
        try:
            validated = BenchRecordV2.model_validate(data)
            outputs[rid] = {"record_id": rid, "data": validated.model_dump(mode="json")}
        except Exception:  # noqa: BLE001
            # Dead-lettered, but keep raw values so gold scoring shows
            # what the model actually returned, not just blanks.
            dead += 1
            outputs[rid] = {"record_id": rid, "data": data, "v2_valid": False}
    return outputs, {"migrated": len(dataset["records"]) - dead, "dead_lettered": dead,
                     "abstentions": abstentions, "citations": dict(citations),
                     "locked_field_violations": locked_violations}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", default=None,
                        help="Azure endpoint; or set AZURE_OPENAI_ENDPOINT")
    parser.add_argument("--deployment", default="gpt-4.1-mini-1")
    parser.add_argument("--helper", default=None,
                        help="path to a module exposing chat_transport (stored-credential helper)")
    parser.add_argument("--max-calls", type=int, default=200)
    parser.add_argument("--out", default="examples/benchmark/real-results.json")
    parser.add_argument("--full-doc", action="store_true",
                        help="give both modes the complete original document per record")
    parser.add_argument("--schema-aware", action="store_true",
                        help="complete documents plus field specs (allowed values/types) "
                             "in both modes; strongest full baseline")
    parser.add_argument("--messy", action="store_true",
                        help="messy real-style documents (typos, chatter, shuffled "
                             "facts, distractor) plus field specs in both modes")
    args = parser.parse_args()
    args.endpoint = args.endpoint or os.environ.get("AZURE_OPENAI_ENDPOINT")
    if not args.endpoint:
        parser.error("--endpoint or AZURE_OPENAI_ENDPOINT is required")

    dataset = generate_dataset()
    if args.messy:
        dataset = with_messy_documents(dataset)
    elif args.full_doc or args.schema_aware:
        dataset = with_full_documents(dataset)
    gold = {g["record_id"]: g["gold"] for g in dataset["gold"]}
    splits = {r["record_id"]: r["split"] for r in dataset["records"]}
    inner = load_transport(args.helper)
    results = {"model_deployment": args.deployment, "endpoint_host": "azure-openai (host removed)",
               "records": 60, "development": 40, "held_out": 20,
               "variant": ("messy_schema_aware_full_document" if args.messy
                           else "schema_aware_full_document" if args.schema_aware
                           else "full_document" if args.full_doc else "short_evidence"),
               "call_cap": args.max_calls, "modes": {}}
    if args.messy:
        results["document_rules"] = (
            "Same 60 records, gold, and complete-document facts as the full-document "
            "test, rewritten deterministically (seeded per record) like messy internal "
            "documents: typos in non-critical words, irrelevant office chatter with "
            "unrelated numbers/dates, facts split across paragraphs and shuffled, "
            "varied date formats (ISO, '10 January 2025', 'Jan. 10, 2025', "
            "'2025/01/10'), score as '42 pts' and '42.0', abbreviations (dept., "
            "approx., CEO spelled out), one duplicated fact with the same value, one "
            "clearly unrelated distractor company/person, inconsistent "
            "capitalisation. Gold facts are unchanged, no contradicting value for any "
            "gold field is introduced, and blank gold fields are never stated. Both "
            "modes receive the identical messy document and field specs.")
        results["documents"] = {e["record_id"]: e["text"] for e in dataset["evidence"]}
    elif args.full_doc or args.schema_aware:
        results["document_rules"] = (
            "Each record gets one complete document in natural sentences containing every "
            "non-blank locked and gold fact (company, person, title/role, event, event date, "
            "acquired company when present, score) plus the original evidence sentence for the "
            "new semantic facts. Blank gold fields are never stated as facts; the ambiguous "
            "headquarters split is not stated, so abstention stays correct. No field names, "
            "answer format, or enum values are leaked. Both modes receive the identical document.")
        results["documents"] = {e["record_id"]: e["text"] for e in dataset["evidence"]}
    if args.schema_aware or args.messy:
        results["prompt_rules"] = (
            "Both modes receive field_specs derived from the target schema: exact allowed "
            "values for enum/Literal fields, types, null-if-not-proven, and field "
            "descriptions. Date boxes carry an exact ISO format instruction "
            "(YYYY-MM-DD, convert any document format), and both modes pass answers "
            "through the same extraction validation, which normalises clear date "
            "answers to YYYY-MM-DD and never guesses ambiguous ones. Partial receives "
            "specs for its 3 requested boxes; full receives specs for all 13 boxes.")
        results["field_specs"] = field_specs(BenchRecordV2, list(_ALL_TARGET_FIELDS))
    total_attempts = 0
    for mode, runner in (("partial", run_partial), ("full", run_full)):
        cap = CallCap(inner, args.max_calls - total_attempts) if inner else None
        extractor = AzureOpenAIExtractor.from_env(
            deployment=args.deployment, max_calls=args.max_calls,
            env={"AZURE_OPENAI_ENDPOINT": args.endpoint,
                 "AZURE_OPENAI_API_KEY": "placeholder-transport-ignores-headers"},
            transport=cap)
        start = time.time()
        outputs, stats = runner(dataset, extractor)
        wall = round(time.time() - start, 2)
        usage = extractor.usage.as_dict()
        attempts = cap.attempts if cap else usage["calls"]
        total_attempts += attempts
        cost = (usage["prompt_tokens"] * PRICE_IN_PER_M
                + usage["completion_tokens"] * PRICE_OUT_PER_M) / 1_000_000
        results["modes"][mode] = {
            **stats, "provider_calls": usage["calls"], "call_attempts": attempts,
            "retries": cap.retries if cap else 0,
            "requested_fields": usage["requested_fields"],
            "prompt_tokens": usage["prompt_tokens"],
            "completion_tokens": usage["completion_tokens"],
            "total_tokens": usage["total_tokens"],
            "wall_seconds": wall, "estimated_cost_usd": round(cost, 6),
            "gold_scoring": score(outputs, gold, splits),
            "outputs": {rid: (out or {}).get("data") for rid, out in outputs.items()},
        }
        print(f"{mode}: calls={usage['calls']} tokens={usage['total_tokens']} "
              f"wall={wall}s cost=${cost:.6f} "
              f"accuracy={results['modes'][mode]['gold_scoring']['per_split']['all']}")
    results["total_call_attempts"] = total_attempts
    results["pricing"] = {"input_usd_per_1m": PRICE_IN_PER_M,
                          "output_usd_per_1m": PRICE_OUT_PER_M, "source": PRICE_SOURCE,
                          "note": "list-price estimate; cached-input discounts not applied"}
    Path(args.out).write_text(json.dumps(results, indent=2, sort_keys=True), encoding="utf-8")
    print(f"wrote {args.out}; total attempts {total_attempts}/{args.max_calls}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
