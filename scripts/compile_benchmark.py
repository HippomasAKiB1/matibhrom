"""
Compile curated benchmark CSVs into validated Matibhrom benchmark artifacts (B2, B7, B9).

Improvements over v1:
- Joins `sourcesGeneral.csv` and `sourcesMedical.csv` by `source_id` so real URLs,
  publishers (`citation`), and `accessed_date` populate `evidence.jsonl` & `corpus.jsonl` (B2).
- Normalizes mixed date formats (`MM/DD/YY`, `YYYY-MM-DD`, BOM, whitespace) to ISO-8601 (B9).
- Preserves dropped/extra items (`GEN_0201-0210` and `en` legal items) in
  `data/benchmark/reserve_items.jsonl` with explicit `drop_reason` (B7).
- Replaces hard-coded topical dev lists with a seeded, group-aware stratified splitter (B7).
"""

from __future__ import annotations

import csv
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from src.schema import CorpusPassage, Evidence, Item
from src.schema_version import SCHEMA_VERSION
from src.validate_data import validate_artifact

ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def normalize_iso_date(raw_date: str, default: str) -> str:
    """Normalize `M/D/YY`, `YYYY-MM-DD`, etc. to strict ISO-8601 YYYY-MM-DD (B9)."""
    val = (raw_date or "").strip()
    if not val:
        return default
    if ISO_DATE_RE.match(val):
        return val
    if "/" in val:
        parts = [p.strip() for p in val.split("/")]
        if len(parts) == 3:
            if len(parts[0]) == 4:
                return f"{parts[0]}-{int(parts[1]):02d}-{int(parts[2]):02d}"
            year = int(parts[2])
            if year < 100:
                year += 2000
            return f"{year:04d}-{int(parts[0]):02d}-{int(parts[1]):02d}"
    return default


def load_clean_csv(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        rows = []
        for r in reader:
            cleaned = {k.lstrip("\ufeff").strip(): (v.strip() if v else "") for k, v in r.items() if k is not None}
            rows.append(cleaned)
    return rows


def load_sources_map(path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    return {row["source_id"]: row for row in load_clean_csv(path) if row.get("source_id")}


def get_legal_group(row: dict) -> str:
    notes = row.get("notes", "")
    m = re.search(r"group_key:([^\s,;]+)", notes)
    if m:
        return m.group(1)
    sub = row.get("subdomain", "")
    return sub if sub else "legal_default"


def assign_stratified_group_splits(
    records: list[dict[str, Any]],
    dev_fraction: float = 0.20,
    seed: int = 42,
) -> dict[str, str]:
    """Seeded, group-aware stratified dev/test splitter per domain (B7).

    Assigns whole `group_key` clusters to `dev` vs `test` within each domain while
    minimizing imbalance across `answer_type` and `risk_tag` distributions.
    """
    rng = random.Random(seed)
    split_by_group: dict[str, str] = {}

    by_domain: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        by_domain[rec["domain"]].append(rec)

    for domain, dom_recs in sorted(by_domain.items()):
        target_dev = round(len(dom_recs) * dev_fraction)
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for rec in dom_recs:
            gkey = rec["group_key"] or rec["evidence_id"]
            groups[gkey].append(rec)

        dom_ans_dist = Counter(r["answer_type"] for r in dom_recs)
        dom_risk_dist = Counter(r["risk_tag"] for r in dom_recs)

        group_keys = sorted(groups.keys())
        rng.shuffle(group_keys)

        # Greedy best-subset match on group sizes + stratified answer_type/risk distribution
        best_choice: set[str] = set()
        best_score = float("inf")

        for trial in range(400):
            cand_keys = list(group_keys)
            rng.shuffle(cand_keys)
            chosen: set[str] = set()
            chosen_recs: list[dict[str, Any]] = []
            for gk in cand_keys:
                g_items = groups[gk]
                if len(chosen_recs) + len(g_items) <= target_dev + 2 and (
                    abs((len(chosen_recs) + len(g_items)) - target_dev) <= abs(len(chosen_recs) - target_dev)
                ):
                    chosen.add(gk)
                    chosen_recs.extend(g_items)
            size_err = abs(len(chosen_recs) - target_dev) * 5.0
            if not chosen_recs:
                continue
            cand_ans = Counter(r["answer_type"] for r in chosen_recs)
            cand_risk = Counter(r["risk_tag"] for r in chosen_recs)
            ans_err = sum(
                abs((cand_ans[k] / len(chosen_recs)) - (dom_ans_dist[k] / len(dom_recs)))
                for k in dom_ans_dist
            )
            risk_err = sum(
                abs((cand_risk[k] / len(chosen_recs)) - (dom_risk_dist[k] / len(dom_recs)))
                for k in dom_risk_dist
            )
            score = size_err + ans_err + risk_err
            if score < best_score:
                best_score = score
                best_choice = chosen

        for gk in group_keys:
            split_by_group[gk] = "dev" if gk in best_choice else "test"

    return split_by_group


def compile_benchmark(output_dir: Path, seed: int = 42) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)

    items_out = output_dir / "items.jsonl"
    evidence_out = output_dir / "evidence.jsonl"
    corpus_out = output_dir / "corpus.jsonl"
    reserve_out = output_dir / "reserve_items.jsonl"

    gen_sources = load_sources_map(REPO_ROOT / "src/datasets/sourcesGeneral.csv")
    med_sources = load_sources_map(REPO_ROOT / "src/datasets/sourcesMedical.csv")

    all_gen = load_clean_csv(REPO_ROOT / "src/datasets/itemsGeneral.csv")
    all_med = load_clean_csv(REPO_ROOT / "src/datasets/itemsMedical.csv")
    all_legal = load_clean_csv(REPO_ROOT / "Dataset/legal_items.csv")

    gen_rows = all_gen[:200]
    med_rows = all_med[:200]
    legal_bn = [r for r in all_legal if r.get("evidence_language") == "bn"]
    legal_en = [r for r in all_legal if r.get("evidence_language") != "bn"]
    legal_rows = legal_bn[:200]

    reserve_records: list[dict[str, Any]] = []
    for r in all_gen[200:]:
        reserve_records.append({"domain": "general", "drop_reason": "beyond_200_cap_reserve", **r})
    for r in all_med[200:]:
        reserve_records.append({"domain": "medical", "drop_reason": "beyond_200_cap_reserve", **r})
    for r in legal_en:
        reserve_records.append({"domain": "legal", "drop_reason": "non_bengali_evidence", **r})
    for r in legal_bn[200:]:
        reserve_records.append({"domain": "legal", "drop_reason": "beyond_200_cap_reserve", **r})

    def map_answer_type(at: str) -> str:
        at_clean = at.lower().strip()
        if at_clean in ("entity", "numeric", "short explanation", "procedure", "citation", "date"):
            return at_clean
        return "short explanation"

    staged_records: list[dict[str, Any]] = []

    for idx, r in enumerate(gen_rows, 1):
        src_info = gen_sources.get(r.get("source_id", ""), {})
        sub = r.get("subdomain") or r.get("source_id") or "gen_default"
        staged_records.append({
            "item_id": f"gen_{idx:04d}",
            "evidence_id": f"ev_gen_{idx:04d}",
            "domain": "general",
            "question_bn": r["question_bn"],
            "question_banglish": r["question_banglish"],
            "gold_answer": r["gold_answer"],
            "answer_type": map_answer_type(r.get("answer_type", "entity")),
            "risk_tag": "normal",
            "group_key": f"{r.get('source_id')}_{sub}",
            "author": r.get("author", ""),
            "evidence_text": r["evidence_full_text"],
            "source_url_or_id": src_info.get("url") or r.get("source_id") or "SRC_GEN",
            "citation": src_info.get("publisher", ""),
            "accessed_date": normalize_iso_date(src_info.get("accessed_date", ""), "2026-09-27"),
            "source_date": normalize_iso_date(r.get("collected_date", ""), "2026-09-27"),
        })

    for idx, r in enumerate(med_rows, 1):
        src_info = med_sources.get(r.get("source_id", ""), {})
        staged_records.append({
            "item_id": f"med_{idx:04d}",
            "evidence_id": f"ev_med_{idx:04d}",
            "domain": "medical",
            "question_bn": r["question_bn"],
            "question_banglish": r["question_banglish"],
            "gold_answer": r["gold_answer"],
            "answer_type": map_answer_type(r.get("answer_type", "short explanation")),
            "risk_tag": "high-stakes",
            "group_key": r.get("source_id") or r.get("subdomain") or "med_default",
            "author": r.get("author", ""),
            "evidence_text": r["evidence_full_text"],
            "source_url_or_id": src_info.get("url") or r.get("source_id") or "BDWHO",
            "citation": src_info.get("publisher", ""),
            "accessed_date": normalize_iso_date(src_info.get("accessed_date", ""), "2026-10-07"),
            "source_date": normalize_iso_date(r.get("collected_date", ""), "2026-10-07"),
        })

    for idx, r in enumerate(legal_rows, 1):
        staged_records.append({
            "item_id": f"law_{idx:04d}",
            "evidence_id": f"ev_law_{idx:04d}",
            "domain": "legal",
            "question_bn": r["question_bn"],
            "question_banglish": r["question_banglish"],
            "gold_answer": r["gold_answer"],
            "answer_type": map_answer_type(r.get("answer_type", "short explanation")),
            "risk_tag": "high-stakes" if r.get("risk_tag") == "high-stakes" else "normal",
            "group_key": get_legal_group(r),
            "author": r.get("author", ""),
            "evidence_text": r["evidence_full_text"],
            "source_url_or_id": r.get("source_id") or "BDLAWS",
            "citation": r.get("subdomain", "Laws of Bangladesh"),
            "accessed_date": normalize_iso_date(r.get("collected_date", ""), "2026-10-03"),
            "source_date": normalize_iso_date(r.get("collected_date", ""), "2026-10-03"),
        })

    split_by_group = assign_stratified_group_splits(staged_records, dev_fraction=0.20, seed=seed)

    items: list[Item] = []
    evidences: list[Evidence] = []
    gold_corpus_passages: list[CorpusPassage] = []

    for rec in staged_records:
        split = split_by_group[rec["group_key"] or rec["evidence_id"]]
        items.append(
            Item(
                schema_version=SCHEMA_VERSION,
                item_id=rec["item_id"],
                domain=rec["domain"],
                question_bn=rec["question_bn"],
                question_banglish=rec["question_banglish"],
                gold_answer=rec["gold_answer"],
                evidence_id=rec["evidence_id"],
                answer_type=rec["answer_type"],
                risk_tag=rec["risk_tag"],
                split=split,
                group_key=rec["group_key"],
                author=rec["author"],
                review_status="unreviewed",
            )
        )
        evidences.append(
            Evidence(
                schema_version=SCHEMA_VERSION,
                evidence_id=rec["evidence_id"],
                text=rec["evidence_text"],
                source_url_or_id=rec["source_url_or_id"],
                source_date=rec["source_date"],
                domain=rec["domain"],
                citation=rec["citation"],
                accessed_date=rec["accessed_date"],
                license="unknown",
            )
        )
        gold_corpus_passages.append(
            CorpusPassage(
                schema_version=SCHEMA_VERSION,
                passage_id=rec["evidence_id"],
                text=rec["evidence_text"],
                source_url_or_id=rec["source_url_or_id"],
                source_date=rec["source_date"],
                domain=rec["domain"],
                is_gold_for=[rec["item_id"]],
            )
        )

    # Preserve existing corpus distractors if present to avoid regenerating unless explicitly requested
    distractor_passages: list[CorpusPassage] = []
    if corpus_out.exists():
        for line in corpus_out.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            p = json.loads(line)
            if not p.get("is_gold_for"):
                p["schema_version"] = SCHEMA_VERSION
                distractor_passages.append(CorpusPassage.model_validate(p))

    full_corpus = gold_corpus_passages + distractor_passages

    with open(items_out, "w", encoding="utf-8") as f:
        for item in items:
            f.write(item.model_dump_json() + "\n")
    with open(evidence_out, "w", encoding="utf-8") as f:
        for ev in evidences:
            f.write(ev.model_dump_json() + "\n")
    with open(corpus_out, "w", encoding="utf-8") as f:
        for p in full_corpus:
            f.write(p.model_dump_json() + "\n")
    with open(reserve_out, "w", encoding="utf-8") as f:
        for r in reserve_records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    n_dev = sum(1 for i in items if i.split == "dev")
    print(f"Compiled {len(items)} items (dev={n_dev}, test={len(items) - n_dev}), {len(reserve_records)} reserve items.")

    struct_errors = validate_artifact(items_out, evidence_out, corpus_out, min_corpus_passages=1000, strict_benchmark=False)
    if struct_errors:
        print(f"STRUCTURAL VALIDATION ERRORS ({len(struct_errors)}):", struct_errors[:10])
        sys.exit(1)

    strict_errors = validate_artifact(items_out, evidence_out, corpus_out, min_corpus_passages=1000, strict_benchmark=True)
    print(f"[INFO] Structural validation PASSED; strict quality gate reports {len(strict_errors)} pending remediation/human items.")


if __name__ == "__main__":
    compile_benchmark(REPO_ROOT / "data" / "benchmark")
