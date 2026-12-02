"""
Compute Inter-Annotator Agreement (IAA) and Cohen's Kappa (§14.5, I2 remediation).

Strict safeguards:
- Only records with `labeler_type == "human"` and `verified_by_human is True`
  are admitted when `require_human=True` (default).
- Refuses to compute IAA unless there are at least 2 distinct human annotators
  and >= 30 overlapping annotated generations (`min_overlap=30`).
- Reports the exact item count `n` used for every kappa metric.
"""

import argparse
import json
import sys
from collections import defaultdict
from itertools import combinations
from pathlib import Path
from typing import Any

import yaml
from sklearn.metrics import cohen_kappa_score

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.validate_data import load_jsonl

MIN_HUMAN_OVERLAP_ITEMS = 30
MIN_HUMAN_ANNOTATORS = 2


def np_isnan(val: float) -> bool:
    import math
    return math.isnan(val)


def compute_pairwise_iaa(
    annotations: list[dict],
    *,
    require_human: bool = True,
    min_overlap: int = MIN_HUMAN_OVERLAP_ITEMS,
) -> dict[str, Any]:
    """Compute pairwise Cohen's kappa and observed agreement across overlap generations."""
    if require_human:
        admitted = [
            a for a in annotations
            if a.get("labeler_type") == "human" and a.get("verified_by_human") is True
        ]
    else:
        admitted = list(annotations)

    distinct_annotators = {a.get("annotator_id") for a in admitted if a.get("annotator_id")}
    if len(distinct_annotators) < MIN_HUMAN_ANNOTATORS:
        raise ValueError(
            f"Refusing to compute IAA: found {len(distinct_annotators)} distinct verified "
            f"human annotator(s), require at least {MIN_HUMAN_ANNOTATORS}."
        )

    by_gen: dict[str, dict[str, dict]] = defaultdict(dict)
    for ann in admitted:
        gid = ann["generation_id"]
        annotator = ann["annotator_id"]
        by_gen[gid][annotator] = ann

    overlap_gids = [gid for gid, rmap in by_gen.items() if len(rmap) >= 2]
    if len(overlap_gids) < min_overlap:
        raise ValueError(
            f"Refusing to compute IAA: found {len(overlap_gids)} overlapping double-annotated "
            f"item(s), require at least {min_overlap}."
        )

    pairs_data: dict[str, dict[str, list[str]]] = {
        "hallucination": {"r1": [], "r2": []},
        "correctness": {"r1": [], "r2": []},
        "error_type": {"r1": [], "r2": []},
        "abstention_status": {"r1": [], "r2": []},
    }

    overlap_pair_count = 0
    for gid in overlap_gids:
        annotators = by_gen[gid]
        for r1, r2 in combinations(sorted(annotators.keys()), 2):
            overlap_pair_count += 1
            ann1 = annotators[r1]
            ann2 = annotators[r2]
            for metric in pairs_data:
                v1 = str(ann1.get(metric, "")).strip().lower()
                v2 = str(ann2.get(metric, "")).strip().lower()
                pairs_data[metric]["r1"].append(v1)
                pairs_data[metric]["r2"].append(v2)

    results: dict[str, Any] = {
        "distinct_human_annotators": sorted(distinct_annotators),
        "num_overlap_items": len(overlap_gids),
        "num_overlap_pairs": overlap_pair_count,
        "metrics": {},
    }

    for metric, vals in pairs_data.items():
        r1 = vals["r1"]
        r2 = vals["r2"]
        n = len(r1)
        if n == 0:
            continue

        agreed = sum(1 for a, b in zip(r1, r2) if a == b)
        po = agreed / n

        try:
            if len(set(r1)) == 1 and len(set(r2)) == 1 and r1[0] == r2[0]:
                kappa = 1.0
            else:
                kappa = float(cohen_kappa_score(r1, r2))
                if np_isnan(kappa):
                    kappa = 0.0
        except Exception as exc:
            raise RuntimeError(f"Failed to compute Cohen's kappa for {metric}: {exc}") from exc

        results["metrics"][metric] = {
            "n": n,
            "observed_agreement": round(po, 4),
            "cohens_kappa": round(kappa, 4),
        }

    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Compute human Cohen's kappa IAA (§14.5)")
    parser.add_argument("--run-id", help="Benchmark run ID")
    parser.add_argument("--annotations", help="Direct path to annotations JSONL")
    parser.add_argument("--output-dir", default="outputs", help="Base output directory")
    parser.add_argument("--config", default="configs/annotation.yaml", help="Path to annotation config")
    parser.add_argument("--threshold", type=float, help="Override kappa threshold (default from config)")
    parser.add_argument("--min-overlap", type=int, default=MIN_HUMAN_OVERLAP_ITEMS)
    parser.add_argument("--pilot", action="store_true", help="Enforce pilot gate threshold (§14.5)")
    parser.add_argument("--json-out", help="Optional path to write results JSON")
    args = parser.parse_args()

    ann_path = None
    if args.annotations:
        ann_path = Path(args.annotations)
    elif args.run_id:
        ann_path = Path(args.output_dir) / args.run_id / "annotations" / "annotations.jsonl"
    else:
        parser.error("Must provide either --annotations or --run-id")

    if not ann_path.exists():
        print(f"Error: annotations file not found at {ann_path}", file=sys.stderr)
        sys.exit(1)

    with open(args.config, encoding="utf-8") as f:
        config = yaml.safe_load(f)

    threshold = args.threshold if args.threshold is not None else float(config.get("kappa_threshold", 0.70))
    annotations = load_jsonl(ann_path)

    try:
        iaa_results = compute_pairwise_iaa(
            annotations,
            require_human=True,
            min_overlap=args.min_overlap,
        )
    except ValueError as exc:
        print(f"IAA REFUSED: {exc}", file=sys.stderr)
        sys.exit(1)

    print("=" * 68)
    print("MATIBHROM HUMAN INTER-ANNOTATOR AGREEMENT (IAA) REPORT")
    print("=" * 68)
    print(f"Source file:           {ann_path}")
    print(f"Human annotators:      {', '.join(iaa_results['distinct_human_annotators'])}")
    print(f"Overlap items:         {iaa_results['num_overlap_items']}")
    print(f"Overlap pairs:         {iaa_results['num_overlap_pairs']}")
    print(f"Target kappa threshold:{threshold:.2f}")
    print("-" * 68)
    print(f"{'Metric':<20} {'N':<8} {'Agreement (Po)':<16} {'Cohen Kappa (k)':<16}")
    print("-" * 68)

    for metric, stats in iaa_results["metrics"].items():
        po_str = f"{stats['observed_agreement']:.2%}"
        kappa_str = f"{stats['cohens_kappa']:.4f}"
        print(f"{metric:<20} {stats['n']:<8} {po_str:<16} {kappa_str:<16}")

    print("=" * 68)

    if args.json_out:
        out_file = Path(args.json_out)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump(iaa_results, f, indent=2)
        print(f"Wrote JSON results to {out_file}")

    if args.pilot:
        print("\n--- PILOT GATE EVALUATION (§14.5) ---")
        metrics = iaa_results.get("metrics", {})
        k_hallucination = metrics.get("hallucination", {}).get("cohens_kappa", 0.0)
        k_correctness = metrics.get("correctness", {}).get("cohens_kappa", 0.0)

        passed = (k_hallucination >= threshold) and (k_correctness >= threshold)
        if passed:
            print(f"[PILOT GATE PASSED] Hallucination k={k_hallucination:.4f} >= {threshold:.2f}, Correctness k={k_correctness:.4f} >= {threshold:.2f}.")
            sys.exit(0)
        else:
            print(f"[PILOT GATE FAILED] Agreement below threshold {threshold:.2f}:")
            if k_hallucination < threshold:
                print(f"  - Hallucination kappa: {k_hallucination:.4f} < {threshold:.2f}")
            if k_correctness < threshold:
                print(f"  - Correctness kappa:   {k_correctness:.4f} < {threshold:.2f}")
            sys.exit(1)


if __name__ == "__main__":
    main()
