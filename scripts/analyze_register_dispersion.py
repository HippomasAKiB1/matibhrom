"""
Direct cross-register embedding dispersion analysis (E5 remediation).

Measures cosine similarity between matched Standard Bangla (`question_bn`) and
Romanized Banglish (`question_banglish`) embeddings directly in dense space,
broken down by domain and split, rather than inferring dispersion only from recall.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.validate_data import load_jsonl


def compute_cross_register_cosine_stats(
    items: list[dict],
    bn_embeddings: np.ndarray,
    bg_embeddings: np.ndarray,
) -> dict[str, Any]:
    """Compute overall and per-domain cosine similarities between matched bn/banglish queries."""
    if len(items) == 0:
        return {"overall": {"n": 0, "mean_cosine": 0.0}, "by_domain": {}}

    bn_norm = bn_embeddings / np.clip(np.linalg.norm(bn_embeddings, axis=1, keepdims=True), 1e-12, None)
    bg_norm = bg_embeddings / np.clip(np.linalg.norm(bg_embeddings, axis=1, keepdims=True), 1e-12, None)
    sims = np.sum(bn_norm * bg_norm, axis=1)

    by_dom: dict[str, list[float]] = defaultdict(list)
    for item, sim in zip(items, sims.tolist()):
        by_dom[item.get("domain", "unknown")].append(float(sim))

    def _summarize(vals: list[float]) -> dict[str, Any]:
        arr = np.array(vals, dtype=float)
        return {
            "n": len(vals),
            "mean_cosine": round(float(np.mean(arr)), 4),
            "median_cosine": round(float(np.median(arr)), 4),
            "std_cosine": round(float(np.std(arr)), 4),
            "min_cosine": round(float(np.min(arr)), 4),
            "max_cosine": round(float(np.max(arr)), 4),
        }

    return {
        "overall": _summarize(sims.tolist()),
        "by_domain": {dom: _summarize(vals) for dom, vals in sorted(by_dom.items())},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure bn vs banglish embedding dispersion.")
    parser.add_argument("--items", default="data/benchmark/items.jsonl")
    parser.add_argument("--model", default="BAAI/bge-m3")
    parser.add_argument("--json-out")
    args = parser.parse_args()

    from src.rag.embedder import Embedder

    items = load_jsonl(Path(args.items))
    embedder = Embedder(model_name=args.model)
    bn_emb = embedder.encode([it["question_bn"] for it in items], normalize=True)
    bg_emb = embedder.encode([it["question_banglish"] for it in items], normalize=True)

    stats = compute_cross_register_cosine_stats(items, bn_emb, bg_emb)
    print(f"Overall bn-banglish cosine similarity (N={stats['overall']['n']}): mean={stats['overall']['mean_cosine']:.4f}")
    for dom, s in stats["by_domain"].items():
        print(f"  {dom}: mean={s['mean_cosine']:.4f}, median={s['median_cosine']:.4f} (n={s['n']})")

    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
