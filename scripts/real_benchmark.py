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
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from extract_migrate.core.paths import get_path, set_path, MISSING  # noqa: E402
from extract_migrate.engine.record import RecordFailure, migrate_record  # noqa: E402
from extract_migrate.extraction.providers import AzureOpenAIExtractor  # noqa: E402
from extract_migrate.extraction.types import EvidenceChunk, ExtractionRequest  # noqa: E402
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
    def summarise(counter: Counter) -> dict:
        total = sum(counter.values())
        return {"correct": counter["correct"], "wrong": counter["wrong"],
                "abstained_blank": counter["abstained_blank"], "total": total,
                "accuracy": round(counter["correct"] / total, 4) if total else None}
    return {"per_field": {k: summarise(v) for k, v in sorted(per_field.items())},
            "per_split": {k: summarise(v) for k, v in sorted(per_split.items())}}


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
                record_id=rid, dirty_fields=list(_ALL_TARGET_FIELDS), evidence=chunks))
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
    args = parser.parse_args()
    args.endpoint = args.endpoint or os.environ.get("AZURE_OPENAI_ENDPOINT")
    if not args.endpoint:
        parser.error("--endpoint or AZURE_OPENAI_ENDPOINT is required")

    dataset = generate_dataset()
    gold = {g["record_id"]: g["gold"] for g in dataset["gold"]}
    splits = {r["record_id"]: r["split"] for r in dataset["records"]}
    inner = load_transport(args.helper)
    results = {"model_deployment": args.deployment, "endpoint_host": "azure-openai (host removed)",
               "records": 60, "development": 40, "held_out": 20,
               "call_cap": args.max_calls, "modes": {}}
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
