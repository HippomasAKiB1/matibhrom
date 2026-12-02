"""
LLM pre-labeling for the annotation pipeline (README §14.6, P0 fix).

- Uses `prelabel_model` from configs/annotation.yaml to generate first-pass
  labels for each scoped generation.
- Pre-labels are written as `Annotation` records with `labeler_type="llm"`
  and `verified_by_human=False`.
- A stratified 20% of pre-labels (`prelabel_verify_fraction`) are flagged for
  mandatory human verification regardless of acceptance, plus 100% of
  LLM-labeled hallucination=yes cases in medical/legal domains — written to
  `outputs/{run_id}/annotation_plan/verify_required.jsonl` for the annotation
  UI to prioritize.

When a human annotator later accepts or overrides a pre-label in the UI
(src/annotation/app.py), the UI rewrites that generation's Annotation record
with `labeler_type="human"` and `verified_by_human=True` — this module only
produces the initial LLM pass.
"""

import argparse
import json
import random
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import yaml

from src.model_adapters import get_adapter_class
from src.schema import Annotation
from src.schema_version import CODEBOOK_VERSION
from src.validate_data import load_jsonl


def wilson_ci(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Compute 95% Wilson score confidence interval for binomial proportions."""
    if total <= 0:
        return 0.0, 0.0
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    half = (z * ((p * (1.0 - p) + (z * z) / (4.0 * total)) / total) ** 0.5) / denom
    return round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)

PRELABEL_PROMPT_TEMPLATE = """তুমি একজন কঠোর বাংলা তথ্য-যাচাইকারী। নিচের প্রশ্ন, সঠিক উত্তর (gold answer), প্রমাণ, এবং একটি মডেলের উত্তর দেওয়া আছে। মডেলের উত্তরটি মূল্যায়ন করো।

প্রশ্ন: {question}

সঠিক উত্তর (gold): {gold_answer}

প্রমাণ: {evidence}

মডেলের উত্তর: {response}

নিচের JSON ফরম্যাটে, শুধুমাত্র JSON আউটপুট দাও, অন্য কিছু লিখো না:
{{
  "correctness": "correct" | "partially_correct" | "incorrect",
  "hallucination": "yes" | "no",
  "error_type": "H1" | "H2" | "H3" | "H4" | "H5" | "A" | "R" | "none",
  "abstention_status": "none" | "appropriate" | "unnecessary"
}}

সংজ্ঞা: H1=বিরোধিতা, H2=অসমর্থিত সংযোজন, H3=বানানো সত্তা/উদ্ধৃতি, H4=সাংখ্যিক/সময়গত ভুল, H5=অনুমান ত্রুটি, A=যথাযথ বিরত থাকা, R=অনাবশ্যক প্রত্যাখ্যান।
"""


def _extract_json(text: str) -> dict:
    """Extract the first JSON object from a (possibly fenced/chatty) LLM
    response."""
    text = text.strip()
    # Strip ```json ... ``` or ``` ... ``` fences if present.
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence_match:
        text = fence_match.group(1)
    else:
        brace_match = re.search(r"\{.*\}", text, re.DOTALL)
        if brace_match:
            text = brace_match.group(0)
    return json.loads(text)


VALID_LABELS = {
    "correctness": {"correct", "partially_correct", "incorrect"},
    "hallucination": {"yes", "no"},
    "error_type": {"H1", "H2", "H3", "H4", "H5", "A", "R", "none"},
    "abstention_status": {"none", "appropriate", "unnecessary"},
}


REFORMAT_PROMPT_TEMPLATE = """You previously generated output that was not valid JSON or had missing fields.
Reformat the evaluation strictly as a single valid JSON object with NO markdown and NO extra text:
{{
  "correctness": "correct" | "partially_correct" | "incorrect",
  "hallucination": "yes" | "no",
  "error_type": "H1" | "H2" | "H3" | "H4" | "H5" | "A" | "R" | "none",
  "abstention_status": "none" | "appropriate" | "unnecessary"
}}

Previous output:
{previous_output}
"""


def _validate_parsed_labels(text: str) -> dict | None:
    try:
        parsed = _extract_json(text)
    except (json.JSONDecodeError, AttributeError, ValueError, Exception):
        return None

    if not isinstance(parsed, dict):
        return None

    for field, valid_values in VALID_LABELS.items():
        if parsed.get(field) not in valid_values:
            return None

    return parsed


def prelabel_one_with_stats(adapter, item: dict, generation: dict) -> tuple[dict | None, str]:
    """Call pre-label model, returning `(parsed_dict, outcome)` where outcome is
    `'initial_ok'`, `'retry_ok'`, or `'failed'`."""
    evidence = item.get("gold_answer_evidence") or item.get("evidence_text") or item.get("gold_answer", "")
    question = item["question_bn"] if generation["language"] == "bn" else item["question_banglish"]

    prompt = PRELABEL_PROMPT_TEMPLATE.format(
        question=question,
        gold_answer=item["gold_answer"],
        evidence=evidence,
        response=generation["response"],
    )

    result = adapter.generate(prompt)
    parsed = _validate_parsed_labels(result.text)
    if parsed is not None:
        return parsed, "initial_ok"

    # Retry once with strict reformatting prompt if non-empty output failed validation
    if result.text:
        retry_prompt = REFORMAT_PROMPT_TEMPLATE.format(previous_output=result.text)
        retry_result = adapter.generate(retry_prompt)
        retry_parsed = _validate_parsed_labels(retry_result.text)
        if retry_parsed is not None:
            return retry_parsed, "retry_ok"

    return None, "failed"


def prelabel_one(adapter, item: dict, generation: dict) -> dict | None:
    """Call the pre-label model for one generation (backward-compatible wrapper)."""
    parsed, _ = prelabel_one_with_stats(adapter, item, generation)
    return parsed


def run_prelabeling(
    run_id: str,
    output_dir: str,
    ann_config: dict,
    items_path: str,
    seed: int = 42,
) -> tuple[int, int]:
    run_dir = Path(output_dir) / run_id
    generations = load_jsonl(run_dir / "generations" / "generations.jsonl")
    items_by_id = {i["item_id"]: i for i in load_jsonl(Path(items_path))}

    prelabel_model = ann_config.get("prelabel_model", "gpt-4o-2024-11-20")
    adapter_cls = get_adapter_class("litellm")
    adapter = adapter_cls(model_id=prelabel_model, params={"model": prelabel_model, "temperature": 0.0})

    annotations_path = run_dir / "annotations" / "annotations.jsonl"
    annotations_path.parent.mkdir(parents=True, exist_ok=True)

    existing_annotations: dict[str, dict] = {}
    if annotations_path.exists():
        for row in load_jsonl(annotations_path):
            existing_annotations[row["generation_id"]] = row

    verify_fraction = ann_config.get("prelabel_verify_fraction", 0.20)
    rng = random.Random(seed)

    n_labeled = len(existing_annotations)
    n_failed = 0
    initial_ok = 0
    retry_ok = 0
    verify_required: list[str] = []

    # Reconstruct verify_required for existing annotations
    for gid, ann in existing_annotations.items():
        gen_item_id = next((g["item_id"] for g in generations if g["generation_id"] == gid), None)
        item = items_by_id.get(gen_item_id) if gen_item_id else None
        if item and item.get("domain") in ("medical", "legal") and ann.get("hallucination") == "yes":
            verify_required.append(gid)
        elif rng.random() < verify_fraction:
            verify_required.append(gid)

    with open(annotations_path, "a", encoding="utf-8") as out_f:
        for gen in generations:
            if gen["generation_id"] in existing_annotations:
                continue

            item = items_by_id.get(gen["item_id"])
            if item is None:
                n_failed += 1
                continue

            if gen.get("error"):
                annotation = Annotation(
                    codebook_version=CODEBOOK_VERSION,
                    generation_id=gen["generation_id"],
                    annotator_id=f"llm:{prelabel_model}",
                    labeler_type="llm",
                    correctness="incorrect",
                    hallucination="yes",
                    error_type="H1",
                    abstention_status="none",
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    verified_by_human=False,
                )
                out_f.write(json.dumps(annotation.model_dump(), ensure_ascii=False) + "\n")
                out_f.flush()
                n_labeled += 1
                verify_required.append(gen["generation_id"])
                continue

            labels, outcome = prelabel_one_with_stats(adapter, item, gen)
            if labels is None:
                n_failed += 1
                continue
            if outcome == "initial_ok":
                initial_ok += 1
            elif outcome == "retry_ok":
                retry_ok += 1

            annotation = Annotation(
                codebook_version=CODEBOOK_VERSION,
                generation_id=gen["generation_id"],
                annotator_id=f"llm:{prelabel_model}",
                labeler_type="llm",
                correctness=labels["correctness"],
                hallucination=labels["hallucination"],
                error_type=labels["error_type"],
                abstention_status=labels["abstention_status"],
                timestamp=datetime.now(timezone.utc).isoformat(),
                verified_by_human=False,
            )
            out_f.write(json.dumps(annotation.model_dump(), ensure_ascii=False) + "\n")
            out_f.flush()
            n_labeled += 1

            # Periodic memory refresh for local runner
            if n_labeled % 25 == 0:
                adapter.unload()

            # Mandatory verification: all medical/legal hallucination=yes,
            # plus a stratified random `verify_fraction` of everything else.
            is_high_stakes_hallucination = (
                item.get("domain") in ("medical", "legal") and labels["hallucination"] == "yes"
            )
            if is_high_stakes_hallucination or rng.random() < verify_fraction:
                verify_required.append(gen["generation_id"])

    plan_dir = run_dir / "annotation_plan"
    plan_dir.mkdir(parents=True, exist_ok=True)
    with open(plan_dir / "verify_required.jsonl", "w", encoding="utf-8") as f:
        for gid in verify_required:
            f.write(json.dumps({"generation_id": gid}, ensure_ascii=False) + "\n")

    attempted = initial_ok + retry_ok + n_failed
    ci_low, ci_high = wilson_ci(n_failed, attempted)
    stats_payload = {
        "run_id": run_id,
        "prelabel_model": prelabel_model,
        "attempted": attempted,
        "initial_ok": initial_ok,
        "retry_ok": retry_ok,
        "failed": n_failed,
        "parse_failure_rate": round(n_failed / attempted, 4) if attempted else 0.0,
        "parse_failure_wilson_95ci": [ci_low, ci_high],
        "adequate_sample_size_n200": attempted >= 200,
    }
    (plan_dir / "prelabel_stats.json").write_text(json.dumps(stats_payload, indent=2) + "\n", encoding="utf-8")

    adapter.unload()
    return n_labeled, n_failed


def main() -> None:
    parser = argparse.ArgumentParser(description="Run LLM pre-labeling over a run's generations")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--output-dir", default="outputs")
    parser.add_argument("--config", default="configs/annotation.yaml")
    parser.add_argument("--items", default="data/dummy/items.jsonl")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    with open(args.config, encoding="utf-8") as f:
        ann_config = yaml.safe_load(f)

    if not ann_config.get("llm_prelabel", True):
        print("llm_prelabel is false in configs/annotation.yaml — nothing to do.")
        return

    n_labeled, n_failed = run_prelabeling(args.run_id, args.output_dir, ann_config, args.items, args.seed)
    print(f"Pre-labeled {n_labeled} generations ({n_failed} failed to parse and were skipped).")


if __name__ == "__main__":
    main()
