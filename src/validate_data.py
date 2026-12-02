"""
Data validation for Matibhrom benchmark (B1-B9 remediation).

Exit non-zero on any error.
Supports `--strict-benchmark` to enforce evidence non-stub checks (B1),
URL provenance (B2), zero near-duplicates (B3), independent Banglish review (B4),
and distractor diversity/contamination checks (B8).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from src.schema import CorpusPassage, Evidence, Item
from src.schema_version import SCHEMA_VERSION

ITEM_ID_RE = re.compile(r"^[a-z]+_\d{4}$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
URL_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)
NEAR_DUPLICATE_JACCARD_THRESHOLD = 0.80
DEFAULT_MIN_CORPUS_PASSAGES = 1000


def tokenize(text: str) -> set[str]:
    cleaned = re.sub(r"[।.,!?;:'\"()\[\]{}\-–—]+", " ", text.strip().lower())
    return {t for t in cleaned.split() if t}


def jaccard(a: str, b: str) -> float:
    ta, tb = tokenize(a), tokenize(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def load_jsonl(path: Path) -> list[dict]:
    records = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def is_stub_evidence(ev_text: str, gold_answer: str, question_bn: str) -> str | None:
    """Detect synthetic answer-stub evidence passages (B1). Returns reason string or None."""
    ev_clean = ev_text.strip()
    gold_clean = gold_answer.strip()
    if ev_clean.startswith("উৎসে প্রদত্ত তথ্য:") or ev_clean == gold_clean:
        return "stub equals prefix+gold_answer"
    if len(ev_clean) < 60:
        return f"evidence too short ({len(ev_clean)} < 60 chars)"
    q_tokens = tokenize(question_bn) - tokenize(gold_clean)
    ev_non_gold_tokens = tokenize(ev_clean) - tokenize(gold_clean)
    if q_tokens and not (q_tokens & ev_non_gold_tokens):
        return "no non-answer words overlap the question"
    return None


def validate_artifact(
    items_path: Path,
    evidence_path: Path,
    corpus_path: Path,
    min_corpus_passages: int = DEFAULT_MIN_CORPUS_PASSAGES,
    strict_benchmark: bool = False,
) -> list[str]:
    errors: list[str] = []

    items_raw = load_jsonl(items_path)
    evidence_raw = load_jsonl(evidence_path)
    corpus_raw = load_jsonl(corpus_path)

    for rec in items_raw:
        if rec.get("schema_version") != SCHEMA_VERSION:
            errors.append(f"schema_version mismatch in {items_path.name} record {rec.get('item_id')}")
    for rec in evidence_raw:
        if rec.get("schema_version") != SCHEMA_VERSION:
            errors.append(f"schema_version mismatch in {evidence_path.name} record {rec.get('evidence_id')}")
    for rec in corpus_raw:
        if rec.get("schema_version") != SCHEMA_VERSION:
            errors.append(f"schema_version mismatch in {corpus_path.name} record {rec.get('passage_id')}")

    items: list[Item] = []
    for rec in items_raw:
        try:
            items.append(Item.model_validate(rec))
        except Exception as exc:
            errors.append(f"Invalid Item {rec.get('item_id')}: {exc}")

    evidences: list[Evidence] = []
    for rec in evidence_raw:
        try:
            evidences.append(Evidence.model_validate(rec))
        except Exception as exc:
            errors.append(f"Invalid Evidence {rec.get('evidence_id')}: {exc}")

    passages: list[CorpusPassage] = []
    for rec in corpus_raw:
        try:
            passages.append(CorpusPassage.model_validate(rec))
        except Exception as exc:
            errors.append(f"Invalid CorpusPassage {rec.get('passage_id')}: {exc}")

    item_ids = [i.item_id for i in items]
    if len(item_ids) != len(set(item_ids)):
        errors.append("Duplicate item_id found")

    ev_ids = [e.evidence_id for e in evidences]
    if len(ev_ids) != len(set(ev_ids)):
        errors.append("Duplicate evidence_id found")

    pass_ids = [p.passage_id for p in passages]
    if len(pass_ids) != len(set(pass_ids)):
        errors.append("Duplicate passage_id found")

    for i in items:
        if not ITEM_ID_RE.match(i.item_id):
            errors.append(f"item_id '{i.item_id}' does not match ^[a-z]+_\\d{{4}}$")
        if not i.question_bn.strip():
            errors.append(f"item {i.item_id}: empty question_bn")
        if not i.question_banglish.strip():
            errors.append(f"item {i.item_id}: empty question_banglish")
        if i.review_date and not ISO_DATE_RE.match(i.review_date):
            errors.append(f"item {i.item_id}: non-ISO review_date '{i.review_date}'")

    ev_id_set = {e.evidence_id for e in evidences}
    for i in items:
        if i.evidence_id not in ev_id_set:
            errors.append(f"item {i.item_id}: evidence_id '{i.evidence_id}' not found")

    item_ev_ids = {i.evidence_id for i in items}
    for e in evidences:
        if e.evidence_id not in item_ev_ids:
            errors.append(f"Orphan evidence {e.evidence_id}: not referenced by any item")
        if not ISO_DATE_RE.match(e.source_date):
            errors.append(f"Evidence {e.evidence_id}: non-ISO source_date '{e.source_date}' (B9)")

    pass_by_id = {p.passage_id: p for p in passages}
    for e in evidences:
        cp = pass_by_id.get(e.evidence_id)
        if cp is None:
            errors.append(f"Evidence {e.evidence_id}: not found in corpus")
        elif cp.text != e.text:
            errors.append(f"Evidence {e.evidence_id}: text mismatch with corpus passage")

    # Split grouping invariant
    split_by_key: dict[str, set[str]] = defaultdict(set)
    for i in items:
        key = i.group_key if i.group_key else i.evidence_id
        split_by_key[key].add(i.split)
    for key, splits in split_by_key.items():
        if len(splits) > 1:
            errors.append(f"group_key/evidence_id '{key}' appears in both dev and test")

    # Exact duplicate questions in test
    test_questions: dict[str, str] = {}
    for i in items:
        if i.split == "test":
            if i.question_bn in test_questions:
                errors.append(
                    f"Duplicate question_bn in test: '{i.question_bn}' ({i.item_id}, {test_questions[i.question_bn]})"
                )
            else:
                test_questions[i.question_bn] = i.item_id

    ev_map = {e.evidence_id: e for e in evidences}

    # Strict benchmark checks (B1, B2, B3, B4, B8)
    if strict_benchmark:
        # B1: Evidence stub check
        for i in items:
            ev = ev_map.get(i.evidence_id)
            if ev:
                stub_reason = is_stub_evidence(ev.text, i.gold_answer, i.question_bn)
                if stub_reason:
                    errors.append(f"[B1 HUMAN-REQUIRED] {i.item_id} ({i.domain}): {stub_reason}")

        # B2: URL provenance check
        for e in evidences:
            if not URL_RE.match(e.source_url_or_id):
                errors.append(f"[B2] Evidence {e.evidence_id}: non-URL source '{e.source_url_or_id}'")

        # B3: Near-duplicate questions across entire benchmark
        for a_idx in range(len(items)):
            for b_idx in range(a_idx + 1, len(items)):
                a = items[a_idx]
                b = items[b_idx]
                sim = jaccard(a.question_bn, b.question_bn)
                if sim >= NEAR_DUPLICATE_JACCARD_THRESHOLD:
                    errors.append(
                        f"[B3] Near-duplicate questions ({a.item_id}, {b.item_id}) Jaccard={sim:.2f}"
                    )

        # B4: Independent second native speaker review
        for i in items:
            if not i.reviewer_id.strip():
                errors.append(f"[B4 HUMAN-REQUIRED] {i.item_id}: missing independent reviewer_id")
            elif i.author.strip() and i.reviewer_id.strip().lower() == i.author.strip().lower():
                errors.append(f"[B4 HUMAN-REQUIRED] {i.item_id}: reviewer_id == author ({i.author})")
            if i.review_status != "approved":
                errors.append(f"[B4 HUMAN-REQUIRED] {i.item_id}: review_status={i.review_status!r}")

        # B8: Distractor uniqueness and false-negative containment checks
        distractors = [p for p in passages if not p.is_gold_for]
        seen_dist_texts: dict[str, str] = {}
        for d in distractors:
            norm_d = re.sub(r"\[অনুচ্ছেদ প্রসঙ্গ কোড:.*?\]", "", d.text).strip()
            if norm_d in seen_dist_texts:
                errors.append(
                    f"[B8] Duplicate distractor body between {seen_dist_texts[norm_d]} and {d.passage_id}"
                )
            else:
                seen_dist_texts[norm_d] = d.passage_id
        for d in distractors:
            for i in items:
                if i.domain == d.domain and len(i.gold_answer.strip()) >= 6 and i.gold_answer.strip() in d.text:
                    errors.append(f"[B8] Distractor {d.passage_id} contains gold_answer of {i.item_id}")

    # Domain counts
    total_domain_counts: dict[str, int] = defaultdict(int)
    for i in items:
        total_domain_counts[i.domain] += 1
    if len(items) == 600:
        for d in ("general", "medical", "legal"):
            if total_domain_counts[d] != 200:
                errors.append(f"Benchmark: expected 200 {d}, got {total_domain_counts[d]}")

    # Dev/test ratio
    n_dev = sum(1 for i in items if i.split == "dev")
    n_test = sum(1 for i in items if i.split == "test")
    if (n_dev + n_test) > 0:
        ratio = n_dev / (n_dev + n_test)
        if abs(ratio - 0.2) > 0.05:
            errors.append(f"Dev/test ratio {ratio:.2f} not close to 0.20")

    for i in items:
        if i.risk_tag == "high-stakes" and i.domain not in ("medical", "legal"):
            errors.append(f"item {i.item_id}: high-stakes risk_tag in {i.domain} domain")
        ev = ev_map.get(i.evidence_id)
        if ev and len(i.gold_answer) > len(ev.text):
            errors.append(f"item {i.item_id}: gold_answer longer than evidence text")

    if len(corpus_raw) < min_corpus_passages:
        errors.append(f"Corpus has {len(corpus_raw)} passages, minimum is {min_corpus_passages}")

    gold_by_domain = defaultdict(set)
    for i in items:
        gold_by_domain[i.domain].add(i.evidence_id)
    distractor_by_domain = defaultdict(int)
    for p in passages:
        if not p.is_gold_for:
            distractor_by_domain[p.domain] += 1
    for d, gold_ids in gold_by_domain.items():
        if distractor_by_domain.get(d, 0) < len(gold_ids):
            errors.append(
                f"Domain '{d}': {len(gold_ids)} gold passages but only {distractor_by_domain.get(d, 0)} distractor(s)"
            )

    return errors


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate Matibhrom benchmark data")
    parser.add_argument("--items", required=True, type=Path, help="Path to items.jsonl")
    parser.add_argument("--evidence", required=True, type=Path, help="Path to evidence.jsonl")
    parser.add_argument("--corpus", required=True, type=Path, help="Path to corpus.jsonl")
    parser.add_argument("--min-corpus", type=int, default=10, help="Minimum corpus passages (default 10)")
    parser.add_argument("--strict-benchmark", action="store_true", help="Enforce B1/B2/B3/B4/B8 quality gates")
    args = parser.parse_args()

    errors = validate_artifact(
        args.items,
        args.evidence,
        args.corpus,
        min_corpus_passages=args.min_corpus,
        strict_benchmark=args.strict_benchmark,
    )

    if errors:
        print("=" * 60)
        print(f"VALIDATION FAILED - {len(errors)} error(s)")
        print("=" * 60)
        for e in errors[:50]:
            print(f"  - {e}")
        if len(errors) > 50:
            print(f"  ... ({len(errors) - 50} additional errors omitted)")
        sys.exit(1)
    else:
        print("=" * 60)
        print("VALIDATION PASSED")
        print("=" * 60)
        sys.exit(0)


if __name__ == "__main__":
    main()
