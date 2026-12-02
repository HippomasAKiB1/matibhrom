"""
Regression tests for Benchmark Data Validation, Splitting, Human Review I/O,
and Reproducible Results Generation (B1-B9, E7).
"""

import csv
import json
from pathlib import Path

import pytest

from scripts.compile_benchmark import assign_stratified_group_splits, normalize_iso_date
from scripts.export_human_review import export_human_worksheets
from scripts.find_near_duplicates import find_near_duplicate_pairs
from scripts.import_human_review import import_evidence_updates, import_item_reviews
from scripts.verify_paper_numbers import verify_paper_numbers
from src.schema import CorpusPassage, Evidence, Item
from src.schema_version import SCHEMA_VERSION
from src.validate_data import is_stub_evidence, validate_artifact


def test_b1_stub_detector_and_strict_validator(tmp_path):
    # Current real benchmark must fail strict mode on General stubs (B1)
    assert is_stub_evidence("উৎসে প্রদত্ত তথ্য: ঢাকা", "ঢাকা", "বাংলাদেশের রাজধানী কী?") is not None
    assert is_stub_evidence("ছোট", "ছোট", "প্রশ্ন কী?") is not None
    assert (
        is_stub_evidence(
            "বাংলাদেশের সংবিধান ১৯৭২ সালের ৪ নভেম্বর গণপরিষদে গৃহীত হয় এবং ১৬ ডিসেম্বর কার্যকর হয়।",
            "৪ নভেম্বর ১৯৭২",
            "বাংলাদেশের সংবিধান কবে গৃহীত হয়?",
        )
        is None
    )

    items_p = tmp_path / "items.jsonl"
    ev_p = tmp_path / "evidence.jsonl"
    corp_p = tmp_path / "corpus.jsonl"

    it = Item(
        schema_version=SCHEMA_VERSION,
        item_id="gen_0001",
        domain="general",
        question_bn="বাংলাদেশের রাজধানী কোনটি?",
        question_banglish="Bangladesh er rajdhani konti?",
        gold_answer="ঢাকা",
        evidence_id="ev_gen_0001",
        answer_type="entity",
        risk_tag="normal",
        split="dev",
        group_key="g1",
        author="a1",
        reviewer_id="a2",
        review_date="2026-12-01",
        review_status="approved",
    )
    ev = Evidence(
        schema_version=SCHEMA_VERSION,
        evidence_id="ev_gen_0001",
        text="উৎসে প্রদত্ত তথ্য: ঢাকা",
        source_url_or_id="https://bangladesh.gov.bd",
        source_date="2026-12-01",
        domain="general",
        citation="Portal",
        accessed_date="2026-12-01",
    )
    cp = CorpusPassage(
        schema_version=SCHEMA_VERSION,
        passage_id="ev_gen_0001",
        text=ev.text,
        source_url_or_id=ev.source_url_or_id,
        source_date=ev.source_date,
        domain="general",
        is_gold_for=["gen_0001"],
    )
    dist = CorpusPassage(
        schema_version=SCHEMA_VERSION,
        passage_id="dist_gen_0001",
        text="বাংলাদেশের কৃষি ও অর্থনীতি সম্পর্কিত একটি সম্পূর্ণ ভিন্ন তথ্যবহুল অনুচ্ছেদ।",
        source_url_or_id="https://bangladesh.gov.bd/agri",
        source_date="2026-12-01",
        domain="general",
        is_gold_for=[],
    )
    items_p.write_text(it.model_dump_json() + "\n", encoding="utf-8")
    ev_p.write_text(ev.model_dump_json() + "\n", encoding="utf-8")
    corp_p.write_text(cp.model_dump_json() + "\n" + dist.model_dump_json() + "\n", encoding="utf-8")

    errs_stub = validate_artifact(items_p, ev_p, corp_p, min_corpus_passages=1, strict_benchmark=True)
    assert any("[B1 HUMAN-REQUIRED]" in e for e in errs_stub)


def test_b3_near_duplicate_finder_and_b9_iso_dates():
    assert normalize_iso_date("10/3/26", "2026-01-01") == "2026-10-03"
    assert normalize_iso_date("2026-10-03", "2026-01-01") == "2026-10-03"

    items = [
        {"item_id": "i1", "domain": "general", "question_bn": "বাংলাদেশের সংবিধান কবে গৃহীত হয় এবং কার্যকর হয়?", "gold_answer": "১৯৭২"},
        {"item_id": "i2", "domain": "general", "question_bn": "বাংলাদেশের সংবিধান কবে গৃহীত হয় ও কার্যকর হয়?", "gold_answer": "১৯৭২"},
        {"item_id": "i3", "domain": "medical", "question_bn": "ডেঙ্গু রোগের প্রধান বাহক মশা কোনটি?", "gold_answer": "এডিস"},
    ]
    pairs = find_near_duplicate_pairs(items, jaccard_threshold=0.70)
    assert len(pairs) == 1
    assert {pairs[0]["item_a"], pairs[0]["item_b"]} == {"i1", "i2"}


def test_b7_stratified_group_split_never_leaks_groups():
    recs = []
    for g in range(10):
        for k in range(3):
            recs.append({
                "item_id": f"gen_{g}_{k}",
                "evidence_id": f"ev_{g}_{k}",
                "domain": "general",
                "answer_type": "entity" if g % 2 == 0 else "numeric",
                "risk_tag": "normal",
                "group_key": f"grp_{g}",
            })
    splits = assign_stratified_group_splits(recs, dev_fraction=0.20, seed=42)
    assert len(splits) == 10
    n_dev_groups = sum(1 for v in splits.values() if v == "dev")
    assert 1 <= n_dev_groups <= 3


def test_human_review_export_import_enforces_independent_reviewer_and_non_stub(tmp_path):
    items_p = tmp_path / "items.jsonl"
    ev_p = tmp_path / "evidence.jsonl"
    corp_p = tmp_path / "corpus.jsonl"

    it = Item(
        schema_version=SCHEMA_VERSION,
        item_id="gen_0001",
        domain="general",
        question_bn="বাংলাদেশের জাতীয় ফুল কোনটি?",
        question_banglish="Bangladesh er jatiyo phul konti?",
        gold_answer="শাপলা",
        evidence_id="ev_gen_0001",
        answer_type="entity",
        risk_tag="normal",
        split="dev",
        group_key="g1",
        author="sabit",
    )
    ev = Evidence(
        schema_version=SCHEMA_VERSION,
        evidence_id="ev_gen_0001",
        text="উৎসে প্রদত্ত তথ্য: শাপলা",
        source_url_or_id="https://bangladesh.gov.bd",
        source_date="2026-10-01",
        domain="general",
    )
    cp = CorpusPassage(
        schema_version=SCHEMA_VERSION,
        passage_id="ev_gen_0001",
        text=ev.text,
        source_url_or_id=ev.source_url_or_id,
        source_date=ev.source_date,
        domain="general",
        is_gold_for=["gen_0001"],
    )
    items_p.write_text(it.model_dump_json() + "\n", encoding="utf-8")
    ev_p.write_text(ev.model_dump_json() + "\n", encoding="utf-8")
    corp_p.write_text(cp.model_dump_json() + "\n", encoding="utf-8")

    handoff = tmp_path / "handoff"
    n_ev, n_rev = export_human_worksheets(items_p, ev_p, handoff)
    assert n_ev == 1 and n_rev == 1

    # Same author as reviewer MUST be rejected
    rev_csv = handoff / "banglish_and_gold_review_todo.csv"
    rows = list(csv.DictReader(rev_csv.open(encoding="utf-8-sig")))
    rows[0]["reviewer_id"] = "sabit"
    rows[0]["review_date_iso"] = "2026-12-02"
    rows[0]["review_status"] = "approved"
    with open(rev_csv, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    with pytest.raises(ValueError, match="reviewer_id == author"):
        import_item_reviews(rev_csv, items_p)

    # Independent reviewer succeeds
    rows[0]["reviewer_id"] = "reviewer_2"
    rows[0]["gold_aliases_pipe_sep"] = "water lily|Nymphaea"
    with open(rev_csv, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    assert import_item_reviews(rev_csv, items_p) == 1

    # Real non-stub evidence update succeeds & propagates to corpus.jsonl
    ev_csv = handoff / "general_evidence_todo.csv"
    ev_rows = list(csv.DictReader(ev_csv.open(encoding="utf-8-sig")))
    ev_rows[0]["new_evidence_full_text"] = "শাপলা বাংলাদেশের জাতীয় ফুল হিসেবে স্বীকৃত এবং দেশের জলাশয়ে ব্যাপকভাবে জন্মায়।"
    with open(ev_csv, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(ev_rows[0].keys()))
        w.writeheader()
        w.writerows(ev_rows)
    assert import_evidence_updates(ev_csv, items_p, ev_p, corp_p) == 1


def test_verify_paper_numbers_passes_on_generated_manifest():
    assert verify_paper_numbers(Path("paper/generated"), Path("paper"), strict=False) == []
