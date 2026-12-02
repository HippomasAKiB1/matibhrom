"""
Automatic Rule-Based Answer Normalizer & Refusal-Aware Matcher CLI (I1, E1, E2).

Uses `src/eval/matcher.py` + `RetrievalLog.gold_retrieved` to score generations
with `labeler_type="rule"`, `annotator_id="rule:normalizer_v2"`, and
`verified_by_human=False`. Never stamps automated matches as human.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.eval.matcher import classify_generation_rule
from src.eval.metrics import compute_metrics
from src.eval.stats import bootstrap_confidence_interval
from src.schema import Annotation
from src.schema_version import CODEBOOK_VERSION
from src.validate_data import load_jsonl


def format_ci(ci: dict) -> str:
    return f"[{ci['lower']:.2f}, {ci['upper']:.2f}]"


def run_rule_evaluation(
    run_1_id: str,
    run_1_name: str,
    run_2_id: str | None = None,
    run_2_name: str | None = None,
    out_dirname: str = "rule_eval_reports",
    items_path: str = "data/benchmark/items.jsonl",
) -> None:
    items = {it["item_id"]: it for it in load_jsonl(Path(items_path))}
    runs = {run_1_name: run_1_id}
    if run_2_id and run_2_name:
        runs[run_2_name] = run_2_id

    evaluated_runs = {}
    for display_name, run_id in runs.items():
        run_dir = Path("outputs") / run_id
        gens = load_jsonl(run_dir / "generations" / "generations.jsonl")
        ret_path = run_dir / "retrieval" / "retrieval_logs.jsonl"
        ret_by_key = {}
        if ret_path.exists():
            for rl in load_jsonl(ret_path):
                ret_by_key.setdefault((rl["item_id"], rl["language"]), rl)

        rule_annotations = []
        for g in gens:
            item = items[g["item_id"]]
            rlog = ret_by_key.get((g["item_id"], g["language"]))
            labels = classify_generation_rule(item, g, retrieval_log=rlog)
            ann = Annotation(
                codebook_version=CODEBOOK_VERSION,
                generation_id=g["generation_id"],
                annotator_id="rule:normalizer_v2",
                labeler_type="rule",
                correctness=labels["correctness"],
                hallucination=labels["hallucination"],
                error_type=labels["error_type"],
                abstention_status=labels["abstention_status"],
                timestamp=datetime.now(timezone.utc).isoformat(),
                verified_by_human=False,
                notes="Automatic rule-based normalizer & refusal-aware matcher (non-human)",
            )
            rule_annotations.append(ann.model_dump())

        rule_ann_path = run_dir / "annotations" / "annotations_rule.jsonl"
        rule_ann_path.parent.mkdir(parents=True, exist_ok=True)
        with open(rule_ann_path, "w", encoding="utf-8") as f:
            for a in rule_annotations:
                f.write(json.dumps(a, ensure_ascii=False) + "\n")

        gen_map = {g["generation_id"]: g for g in gens}
        joined = []
        for a in rule_annotations:
            row = dict(gen_map[a["generation_id"]])
            row.update(a)
            joined.append(row)
        evaluated_runs[display_name] = joined

    pub_dir = Path("outputs") / out_dirname
    pub_dir.mkdir(parents=True, exist_ok=True)
    summary_lines = [
        "# Matibhrom Automatic Rule-Based Evaluation Summary (Non-Human)\n\n",
        "> Labeler: `rule:normalizer_v2` (`labeler_type=\"rule\"`, `verified_by_human=False`)\n\n",
        "| Model | Condition | Hallucination (95% CI) | Overall Acc | Answered Acc | Coverage | Approp. Abst | Unnec. Refusal |\n",
        "|---|---|---|---|---|---|---|---|\n",
    ]
    for display_name, rows in evaluated_runs.items():
        for cond in ["C0", "C1", "C2", "C3"]:
            c_rows = [r for r in rows if r["condition"] == cond]
            if not c_rows:
                continue
            m = compute_metrics(c_rows)
            hal_vals = [1.0 if r["hallucination"] == "yes" else 0.0 for r in c_rows]
            ci = bootstrap_confidence_interval(hal_vals) if hal_vals else {"lower": 0.0, "upper": 0.0}
            summary_lines.append(
                f"| {display_name} | {cond} | {m['hallucination_rate']:.3f} {format_ci(ci)} | "
                f"{m['overall_accuracy']:.3f} | {m['selective_accuracy']:.3f} | {m['coverage']:.3f} | "
                f"{m['appropriate_abstention_rate']:.3f} | {m['unnecessary_refusal_rate']:.3f} |\n"
            )

    with open(pub_dir / "rule_eval_summary.md", "w", encoding="utf-8") as f:
        f.write("".join(summary_lines))

    print(f"Wrote automatic rule evaluation reports to {pub_dir}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Automatic Rule-Based Evaluation (Non-Human)")
    parser.add_argument("--run-1", required=True, help="First run ID")
    parser.add_argument("--name-1", required=True, help="First model display name")
    parser.add_argument("--run-2", help="Optional second run ID")
    parser.add_argument("--name-2", help="Optional second model display name")
    parser.add_argument("--out-dir", default="rule_eval_reports", help="Output directory name inside outputs/")
    parser.add_argument("--items", default="data/benchmark/items.jsonl", help="Items JSONL path")
    args = parser.parse_args()

    run_rule_evaluation(
        run_1_id=args.run_1,
        run_1_name=args.name_1,
        run_2_id=args.run_2,
        run_2_name=args.name_2,
        out_dirname=args.out_dir,
        items_path=args.items,
    )
