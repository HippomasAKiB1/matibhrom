"""
Import completed HUMAN-REQUIRED review CSVs back into benchmark JSONL files (B1, B4, B5).

Validates strictly on import:
- New General evidence passages must pass `is_stub_evidence(...) == None` (>= 60 chars,
  not equal to `prefix + gold_answer`, non-answer word overlap with question).
- `reviewer_id` must be non-empty and MUST NOT equal `author`.
- `review_date_iso` must be valid ISO-8601 (`YYYY-MM-DD`).
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.schema import CorpusPassage, Evidence, Item
from src.validate_data import is_stub_evidence, load_jsonl

ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def import_evidence_updates(
    ev_csv: Path,
    items_path: Path,
    evidence_path: Path,
    corpus_path: Path,
) -> int:
    items_by_id = {i["item_id"]: i for i in load_jsonl(items_path)}
    evidences = load_jsonl(evidence_path)
    ev_by_id = {e["evidence_id"]: e for e in evidences}
    corpus = load_jsonl(corpus_path)

    updates: dict[str, str] = {}
    with open(ev_csv, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            new_text = (row.get("new_evidence_full_text") or "").strip()
            if not new_text:
                continue
            item = items_by_id.get(row["item_id"])
            if not item:
                raise ValueError(f"Unknown item_id {row['item_id']!r} in {ev_csv}")
            reason = is_stub_evidence(new_text, item["gold_answer"], item["question_bn"])
            if reason:
                raise ValueError(f"Rejected evidence for {item['item_id']}: {reason}")
            updates[row["evidence_id"]] = new_text

    if not updates:
        return 0

    with open(evidence_path, "w", encoding="utf-8") as f:
        for ev in evidences:
            if ev["evidence_id"] in updates:
                ev["text"] = updates[ev["evidence_id"]]
            f.write(Evidence.model_validate(ev).model_dump_json() + "\n")

    with open(corpus_path, "w", encoding="utf-8") as f:
        for p in corpus:
            if p["passage_id"] in updates:
                p["text"] = updates[p["passage_id"]]
            f.write(CorpusPassage.model_validate(p).model_dump_json() + "\n")

    return len(updates)


def import_item_reviews(review_csv: Path, items_path: Path) -> int:
    items = load_jsonl(items_path)
    items_by_id = {i["item_id"]: i for i in items}
    updated_count = 0

    with open(review_csv, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            item = items_by_id.get(row["item_id"])
            if not item:
                continue
            reviewer = (row.get("reviewer_id") or "").strip()
            rdate = (row.get("review_date_iso") or "").strip()
            rstatus = (row.get("review_status") or "").strip()
            if not reviewer or rstatus == "unreviewed":
                continue
            author = (item.get("author") or "").strip()
            if author and reviewer.lower() == author.lower():
                raise ValueError(f"Independent review violation on {item['item_id']}: reviewer_id == author ({author})")
            if rdate and not ISO_DATE_RE.match(rdate):
                raise ValueError(f"Non-ISO review_date {rdate!r} on {item['item_id']} (expected YYYY-MM-DD)")
            if rstatus not in ("approved", "needs_revision"):
                raise ValueError(f"Invalid review_status {rstatus!r} on {item['item_id']}")

            item["reviewer_id"] = reviewer
            item["review_date"] = rdate
            item["review_status"] = rstatus
            if (row.get("revised_question_banglish") or "").strip():
                item["question_banglish"] = row["revised_question_banglish"].strip()
            if (row.get("revised_gold_answer") or "").strip():
                item["gold_answer"] = row["revised_gold_answer"].strip()
            aliases = [a.strip() for a in (row.get("gold_aliases_pipe_sep") or "").split("|") if a.strip()]
            facts = [fc.strip() for fc in (row.get("gold_facts_pipe_sep") or "").split("|") if fc.strip()]
            item["gold_aliases"] = aliases
            item["gold_facts"] = facts
            updated_count += 1

    if updated_count > 0:
        with open(items_path, "w", encoding="utf-8") as f:
            for it in items:
                f.write(Item.model_validate(it).model_dump_json() + "\n")

    return updated_count


def main() -> None:
    parser = argparse.ArgumentParser(description="Import verified human review CSVs into benchmark JSONL.")
    parser.add_argument("--evidence-csv", type=Path)
    parser.add_argument("--review-csv", type=Path)
    parser.add_argument("--items", default="data/benchmark/items.jsonl", type=Path)
    parser.add_argument("--evidence", default="data/benchmark/evidence.jsonl", type=Path)
    parser.add_argument("--corpus", default="data/benchmark/corpus.jsonl", type=Path)
    args = parser.parse_args()

    if args.evidence_csv and args.evidence_csv.exists():
        n_ev = import_evidence_updates(args.evidence_csv, args.items, args.evidence, args.corpus)
        print(f"Updated {n_ev} evidence/corpus passages.")
    if args.review_csv and args.review_csv.exists():
        n_rev = import_item_reviews(args.review_csv, args.items)
        print(f"Updated {n_rev} item review records.")


if __name__ == "__main__":
    main()
