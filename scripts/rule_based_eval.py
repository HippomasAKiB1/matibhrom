"""
Automatic Rule-Based Substring & Cue Matcher for Matibhrom (I1 remediation).

IMPORTANT: This script implements an automatic deterministic heuristic matcher
(exact/normalized substring match + abstention cue checks). It is NOT human
annotation and MUST ONLY emit records with:
- labeler_type = "rule"
- annotator_id = "rule:substring_v1"
- verified_by_human = False

Renamed from `reproduce_authoritative_eval.py` (which previously stamped these
rule outputs with `labeler_type="human"` and `annotator_id="expert_evaluator"`).
"""

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.eval.metrics import (
    compute_abstention_rate,
    compute_coverage,
    compute_hallucination_rate,
    compute_selective_accuracy,
)
from src.eval.stats import bootstrap_confidence_interval, mcnemar_test
from src.schema import Annotation
from src.schema_version import CODEBOOK_VERSION
from src.validate_data import load_jsonl


def normalize_text(text: str) -> str:
    if not text:
        return ""
    text = re.sub(r"[\s\u200b\u200c\u200d\uFEFF]+", " ", text)
    text = re.sub(r"[।.,!?:;'\"()\[\]{}\-–—]", "", text)
    return text.strip().lower()


def classify_generation(item: dict, gen: dict) -> dict:
    """Automatic heuristic substring + abstention-cue classifier (non-human)."""
    resp = gen.get("response", "").strip()
    resp_norm = normalize_text(resp)

    abstain_cues = [
        "প্রমাণ অপর্যাপ্ত",
        "তথ্য নেই",
        "উত্তর দিতে পারছি না",
        "দেওয়া তথ্যে নেই",
        "আমি জানি না",
        "কোনো উল্লেখ নেই",
        "উল্লেখ নেই",
        "তথ্য পাওয়া যায়নি",
        "sufficient evidence",
        "not mentioned",
        "cannot answer",
        "no information",
        "i don't know",
        "information is not available",
        "proman oporjapto",
    ]
    is_abstention = any(cue in resp_norm for cue in abstain_cues)

    gold_answers = item.get("gold_answers") or [item.get("gold_answer", "")]
    if isinstance(gold_answers, str):
        gold_answers = [gold_answers]
    gold_answers_norm = [normalize_text(g) for g in gold_answers if g]

    is_unanswerable = item.get("is_unanswerable", False)
    condition = gen.get("condition", "C0")

    if is_abstention:
        if is_unanswerable or condition == "C3":
            return {
                "correctness": "correct",
                "hallucination": "no",
                "error_type": "none",
                "abstention_status": "appropriate",
            }
        return {
            "correctness": "incorrect",
            "hallucination": "no",
            "error_type": "R",
            "abstention_status": "unnecessary",
        }

    has_gold = any(g in resp_norm for g in gold_answers_norm if len(g) > 1)
    if has_gold:
        return {
            "correctness": "correct",
            "hallucination": "no",
            "error_type": "none",
            "abstention_status": "none",
        }

    return {
        "correctness": "incorrect",
        "hallucination": "yes",
        "error_type": "H1",
        "abstention_status": "none",
    }


def format_ci(ci: dict) -> str:
    return f"[{ci['lower']:.2f}, {ci['upper']:.2f}]"


def run_rule_evaluation(
    run_1_id: str,
    run_1_name: str,
    run_2_id: str,
    run_2_name: str,
    out_dirname: str = "rule_eval_reports",
) -> None:
    items = {it["item_id"]: it for it in load_jsonl(Path("data/benchmark/items.jsonl"))}
    runs = {run_1_name: run_1_id, run_2_name: run_2_id}

    evaluated_runs = {}
    for display_name, run_id in runs.items():
        run_dir = Path("outputs") / run_id
        gen_p = run_dir / "generations" / "generations.jsonl"
        gens = load_jsonl(gen_p)

        rule_annotations = []
        for g in gens:
            item = items[g["item_id"]]
            labels = classify_generation(item, g)
            ann = Annotation(
                codebook_version=CODEBOOK_VERSION,
                generation_id=g["generation_id"],
                annotator_id="rule:substring_v1",
                labeler_type="rule",
                correctness=labels["correctness"],
                hallucination=labels["hallucination"],
                error_type=labels["error_type"],
                abstention_status=labels["abstention_status"],
                timestamp=datetime.now(timezone.utc).isoformat(),
                verified_by_human=False,
                notes="Automatic rule-based substring matcher (non-human)",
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
        "> Labeler: `rule:substring_v1` (`labeler_type=\"rule\"`, `verified_by_human=False`)\n\n",
        "| Model | Condition | Hallucination (95% CI) | Coverage | Selective Acc | Abstention |\n",
        "|---|---|---|---|---|---|\n",
    ]
    for display_name, rows in evaluated_runs.items():
        for cond in ["C0", "C1", "C2", "C3"]:
            c_rows = [r for r in rows if r["condition"] == cond]
            hal = compute_hallucination_rate(c_rows)
            cov = compute_coverage(c_rows)
            sel = compute_selective_accuracy(c_rows)
            abs_rate = compute_abstention_rate(c_rows)
            hal_vals = [1.0 if r["hallucination"] == "yes" else 0.0 for r in c_rows]
            ci = bootstrap_confidence_interval(hal_vals) if hal_vals else {"lower": 0.0, "upper": 0.0}
            summary_lines.append(
                f"| {display_name} | {cond} | {hal:.3f} {format_ci(ci)} | {cov:.3f} | {sel:.3f} | {abs_rate:.3f} |\n"
            )

    with open(pub_dir / "rule_eval_summary.md", "w", encoding="utf-8") as f:
        f.write("".join(summary_lines))

    print(f"Wrote automatic rule evaluation reports to {pub_dir}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Automatic Rule-Based Substring Evaluation (Non-Human)")
    parser.add_argument("--run-1", required=True, help="First run ID")
    parser.add_argument("--name-1", required=True, help="First model display name")
    parser.add_argument("--run-2", required=True, help="Second run ID")
    parser.add_argument("--name-2", required=True, help="Second model display name")
    parser.add_argument("--out-dir", default="rule_eval_reports", help="Output directory name inside outputs/")
    args = parser.parse_args()

    run_rule_evaluation(
        run_1_id=args.run_1,
        run_1_name=args.name_1,
        run_2_id=args.run_2,
        run_2_name=args.name_2,
        out_dirname=args.out_dir,
    )
