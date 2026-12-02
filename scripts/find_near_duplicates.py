"""
Near-duplicate question detector and removal tracker (B3 remediation).

Scans benchmark items for pairs above token Jaccard threshold (default 0.80)
and optionally multilingual cosine similarity, emitting a CSV for team review
and recording removed duplicate items in `data/benchmark/removed_items.csv`.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.validate_data import jaccard, load_jsonl


def find_near_duplicate_pairs(
    items: list[dict[str, Any]],
    jaccard_threshold: float = 0.80,
    embeddings: np.ndarray | None = None,
    cosine_threshold: float = 0.92,
) -> list[dict[str, Any]]:
    """Return sorted near-duplicate candidate pairs."""
    pairs: list[dict[str, Any]] = []
    n = len(items)
    cos_mat: np.ndarray | None = None
    if embeddings is not None and len(embeddings) == n:
        norms = np.clip(np.linalg.norm(embeddings, axis=1, keepdims=True), 1e-12, None)
        normed = embeddings / norms
        cos_mat = normed @ normed.T

    for i in range(n):
        for j in range(i + 1, n):
            a, b = items[i], items[j]
            jac = jaccard(a.get("question_bn", ""), b.get("question_bn", ""))
            cos_sim = float(cos_mat[i, j]) if cos_mat is not None else None
            if jac >= jaccard_threshold or (cos_sim is not None and cos_sim >= cosine_threshold):
                pairs.append(
                    {
                        "item_a": a["item_id"],
                        "item_b": b["item_id"],
                        "domain_a": a.get("domain", ""),
                        "domain_b": b.get("domain", ""),
                        "jaccard": round(jac, 4),
                        "cosine": round(cos_sim, 4) if cos_sim is not None else "",
                        "question_a": a.get("question_bn", ""),
                        "question_b": b.get("question_bn", ""),
                        "gold_a": a.get("gold_answer", ""),
                        "gold_b": b.get("gold_answer", ""),
                        "recommended_remove": b["item_id"],
                        "human_decision": "",
                        "reason": f"jaccard={jac:.2f}",
                    }
                )
    pairs.sort(key=lambda r: r["jaccard"], reverse=True)
    return pairs


def write_near_duplicate_csv(pairs: list[dict[str, Any]], out_csv: Path) -> None:
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "item_a",
        "item_b",
        "domain_a",
        "domain_b",
        "jaccard",
        "cosine",
        "question_a",
        "question_b",
        "gold_a",
        "gold_b",
        "recommended_remove",
        "human_decision",
        "reason",
    ]
    with open(out_csv, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(pairs)


def main() -> None:
    parser = argparse.ArgumentParser(description="Find near-duplicate benchmark questions (B3).")
    parser.add_argument("--items", default="data/benchmark/items.jsonl")
    parser.add_argument("--jaccard-threshold", type=float, default=0.80)
    parser.add_argument("--cosine-threshold", type=float, default=0.92)
    parser.add_argument("--use-embeddings", action="store_true", help="Also score BGE-M3 cosine similarity")
    parser.add_argument("--out-csv", default="human_handoff/near_duplicate_review.csv")
    args = parser.parse_args()

    items = load_jsonl(Path(args.items))
    embeddings = None
    if args.use_embeddings:
        from src.rag.embedder import Embedder
        embedder = Embedder()
        embeddings = embedder.encode([it["question_bn"] for it in items], normalize=True)

    pairs = find_near_duplicate_pairs(
        items,
        jaccard_threshold=args.jaccard_threshold,
        embeddings=embeddings,
        cosine_threshold=args.cosine_threshold,
    )
    write_near_duplicate_csv(pairs, Path(args.out_csv))
    print(f"Found {len(pairs)} near-duplicate candidate pair(s) (Jaccard >= {args.jaccard_threshold}).")
    print(f"Review sheet written to {args.out_csv}")


if __name__ == "__main__":
    main()
