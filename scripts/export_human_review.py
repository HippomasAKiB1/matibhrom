"""
Export HUMAN-REQUIRED review worksheets for the research team (B1, B4, B5).

Never fabricates human edits. Emits clean UTF-8-SIG CSVs with blank human
response columns so native Bengali reviewers and domain leads can supply:
1. `human_handoff/general_evidence_todo.csv` — real multi-sentence contextual
   passages from cited official URLs (replacing the 30-char stubs, B1).
2. `human_handoff/banglish_and_gold_review_todo.csv` — independent second
   native-speaker verification (`reviewer_id != author`), canonical gold
   refinements, `gold_aliases`, and atomic `gold_facts` (B4, B5).
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.validate_data import is_stub_evidence, load_jsonl


def export_human_worksheets(
    items_path: Path,
    evidence_path: Path,
    out_dir: Path,
) -> tuple[int, int]:
    out_dir.mkdir(parents=True, exist_ok=True)
    items = load_jsonl(items_path)
    ev_by_id = {e["evidence_id"]: e for e in load_jsonl(evidence_path)}

    # 1. General / stub evidence worksheet (B1)
    stub_rows = []
    for it in items:
        ev = ev_by_id.get(it["evidence_id"], {})
        reason = is_stub_evidence(ev.get("text", ""), it["gold_answer"], it["question_bn"])
        if reason or it["domain"] == "general":
            stub_rows.append({
                "item_id": it["item_id"],
                "evidence_id": it["evidence_id"],
                "domain": it["domain"],
                "source_url": ev.get("source_url_or_id", ""),
                "citation": ev.get("citation", ""),
                "question_bn": it["question_bn"],
                "gold_answer": it["gold_answer"],
                "current_stub_text": ev.get("text", ""),
                "issue_detected": reason or "general_domain_review",
                "new_evidence_full_text": "",
                "evidence_editor_id": "",
                "edit_date_iso": "",
            })

    ev_csv = out_dir / "general_evidence_todo.csv"
    if stub_rows:
        with open(ev_csv, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=list(stub_rows[0].keys()))
            writer.writeheader()
            writer.writerows(stub_rows)

    # 2. Banglish & Gold-Answer review worksheet (B4, B5)
    review_rows = []
    for it in items:
        ev = ev_by_id.get(it["evidence_id"], {})
        review_rows.append({
            "item_id": it["item_id"],
            "domain": it["domain"],
            "answer_type": it["answer_type"],
            "author": it.get("author", ""),
            "question_bn": it["question_bn"],
            "question_banglish": it["question_banglish"],
            "gold_answer": it["gold_answer"],
            "gold_aliases_pipe_sep": "|".join(it.get("gold_aliases") or []),
            "gold_facts_pipe_sep": "|".join(it.get("gold_facts") or []),
            "evidence_preview": ev.get("text", "")[:240],
            "reviewer_id": it.get("reviewer_id", ""),
            "review_date_iso": it.get("review_date", ""),
            "review_status": it.get("review_status", "unreviewed"),
            "revised_question_banglish": "",
            "revised_gold_answer": "",
        })

    rev_csv = out_dir / "banglish_and_gold_review_todo.csv"
    with open(rev_csv, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(review_rows[0].keys()))
        writer.writeheader()
        writer.writerows(review_rows)

    return len(stub_rows), len(review_rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Export HUMAN-REQUIRED review CSVs.")
    parser.add_argument("--items", default="data/benchmark/items.jsonl")
    parser.add_argument("--evidence", default="data/benchmark/evidence.jsonl")
    parser.add_argument("--out-dir", default="human_handoff")
    args = parser.parse_args()

    n_ev, n_rev = export_human_worksheets(Path(args.items), Path(args.evidence), Path(args.out_dir))
    print(f"Exported {n_ev} evidence rows -> {args.out_dir}/general_evidence_todo.csv")
    print(f"Exported {n_rev} review rows   -> {args.out_dir}/banglish_and_gold_review_todo.csv")


if __name__ == "__main__":
    main()
