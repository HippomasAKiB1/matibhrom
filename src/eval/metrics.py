"""
Evaluation metrics for Matibhrom (E2, E5, E8, G8 remediation).
"""

import csv
from collections import defaultdict
from pathlib import Path
from typing import Any


def summarize_labeler_provenance(annotations: list[dict]) -> dict[str, Any]:
    """Summarize labeler_type provenance; never conflate rule/llm with human."""
    counts = {"human": 0, "rule": 0, "llm": 0, "other": 0, "verified_by_human": 0}
    for a in annotations:
        lt = a.get("labeler_type")
        if lt in ("human", "rule", "llm"):
            counts[lt] += 1
        else:
            counts["other"] += 1
        if lt == "human" and a.get("verified_by_human") is True:
            counts["verified_by_human"] += 1
    total = len(annotations)
    counts["total"] = total
    counts["is_human_verified"] = total > 0 and counts["human"] == total and counts["verified_by_human"] == total
    return counts


def deduplicate_retrieval_logs(retrieval_logs: list[dict]) -> list[dict]:
    """Keep exactly one RetrievalLog per (item_id, language) pair (G8, E5)."""
    seen: set[tuple[str, str]] = set()
    deduped: list[dict] = []
    for log in retrieval_logs:
        key = (str(log.get("item_id", "")), str(log.get("language", "")))
        if key not in seen:
            seen.add(key)
            deduped.append(log)
    return deduped


def compute_hallucination_rate(annotations: list[dict]) -> float:
    """Fraction of all annotations with hallucination=yes."""
    if not annotations:
        return 0.0
    hallucinations = sum(1 for a in annotations if a.get("hallucination") == "yes")
    return hallucinations / len(annotations)


def compute_overall_accuracy(annotations: list[dict]) -> float:
    """Accuracy over ALL annotations (correct + 0.5 * partially_correct) / N."""
    if not annotations:
        return 0.0
    correct = sum(1 for a in annotations if a.get("correctness") == "correct")
    partially = sum(1 for a in annotations if a.get("correctness") == "partially_correct")
    return (correct + 0.5 * partially) / len(annotations)


def compute_coverage(annotations: list[dict]) -> float:
    """Fraction with a substantive (non-abstention, non-refusal) answer."""
    if not annotations:
        return 0.0
    substantive = sum(
        1
        for a in annotations
        if a.get("abstention_status") == "none" and a.get("error_type") not in ("A", "R")
    )
    return substantive / len(annotations)


def compute_selective_accuracy(annotations: list[dict]) -> float:
    """Answered-accuracy among non-abstained substantive responses (0.5 credit for partial)."""
    answered = [
        a
        for a in annotations
        if a.get("abstention_status") == "none" and a.get("error_type") not in ("A", "R")
    ]
    if not answered:
        return 0.0
    correct = sum(1 for a in answered if a.get("correctness") == "correct")
    partially = sum(1 for a in answered if a.get("correctness") == "partially_correct")
    return (correct + 0.5 * partially) / len(answered)


def compute_hallucination_among_answered(annotations: list[dict]) -> float:
    """Fraction with hallucination=yes among substantive answered cases only (E2)."""
    answered = [
        a
        for a in annotations
        if a.get("abstention_status") == "none" and a.get("error_type") not in ("A", "R")
    ]
    if not answered:
        return 0.0
    return sum(1 for a in answered if a.get("hallucination") == "yes") / len(answered)


def compute_unsupported_claim_rate(annotations: list[dict]) -> float:
    """Fraction with H2/H3 among partially correct."""
    partially_correct = [a for a in annotations if a.get("correctness") == "partially_correct"]
    if not partially_correct:
        return 0.0
    unsupported = sum(1 for a in partially_correct if a.get("error_type") in ("H2", "H3"))
    return unsupported / len(partially_correct)


def compute_abstention_rate(annotations: list[dict]) -> float:
    """Fraction with abstention_status != none (includes both appropriate abstention and refusal)."""
    if not annotations:
        return 0.0
    abstentions = sum(1 for a in annotations if a.get("abstention_status") != "none")
    return abstentions / len(annotations)


def compute_appropriate_abstention_rate(annotations: list[dict]) -> float:
    """Fraction with appropriate abstention (abstention_status == 'appropriate')."""
    if not annotations:
        return 0.0
    return sum(1 for a in annotations if a.get("abstention_status") == "appropriate") / len(annotations)


def compute_unnecessary_refusal_rate(annotations: list[dict]) -> float:
    """Fraction with unnecessary refusal (abstention_status == 'unnecessary' or error_type == 'R')."""
    if not annotations:
        return 0.0
    return sum(
        1 for a in annotations if a.get("abstention_status") == "unnecessary" or a.get("error_type") == "R"
    ) / len(annotations)


def compute_tier2_abstention_rate(annotations: list[dict]) -> float:
    """Fraction flagged as tier-2 abstention candidates."""
    if not annotations:
        return 0.0
    tier2 = sum(1 for a in annotations if a.get("tier2_abstention_candidate") is True)
    return tier2 / len(annotations)


def compute_retrieval_recall(retrieval_logs: list[dict]) -> float:
    """Fraction of deduplicated (item_id, language) queries where gold evidence was retrieved."""
    deduped = deduplicate_retrieval_logs(retrieval_logs)
    if not deduped:
        return 0.0
    retrieved = sum(1 for r in deduped if r.get("gold_retrieved") is True)
    return retrieved / len(deduped)


def compute_retrieval_mrr(retrieval_logs: list[dict]) -> float:
    """Mean Reciprocal Rank (MRR) of the gold evidence across deduplicated retrieval logs (E5)."""
    deduped = deduplicate_retrieval_logs(retrieval_logs)
    if not deduped:
        return 0.0
    rr_sum = 0.0
    for log in deduped:
        gold_ev = log.get("gold_evidence_id")
        for idx, p in enumerate(log.get("retrieved", []), 1):
            ev = p.get("evidence_id") or str(p.get("passage_id", "")).split("::chunk_")[0]
            rank = int(p.get("rank") or idx)
            if ev == gold_ev and rank > 0:
                rr_sum += 1.0 / rank
                break
    return rr_sum / len(deduped)


def compute_risk_coverage_summary(annotations: list[dict]) -> dict[str, Any]:
    """Compute risk-coverage operating point summary separating risk on answered vs coverage."""
    cov = compute_coverage(annotations)
    sel_risk = compute_hallucination_among_answered(annotations)
    overall_acc = compute_overall_accuracy(annotations)
    return {
        "coverage": round(cov, 4),
        "answered_risk": round(sel_risk, 4),
        "answered_accuracy": round(compute_selective_accuracy(annotations), 4),
        "overall_accuracy": round(overall_acc, 4),
        "unnecessary_refusal_rate": round(compute_unnecessary_refusal_rate(annotations), 4),
    }


def compute_metrics(
    annotations: list[dict],
    retrieval_logs: list[dict] | None = None,
) -> dict[str, float]:
    """Compute all primary and joint abstention/refusal metrics."""
    metrics: dict[str, float] = {
        "hallucination_rate": compute_hallucination_rate(annotations),
        "hallucination_among_answered": compute_hallucination_among_answered(annotations),
        "overall_accuracy": compute_overall_accuracy(annotations),
        "coverage": compute_coverage(annotations),
        "selective_accuracy": compute_selective_accuracy(annotations),
        "unsupported_claim_rate": compute_unsupported_claim_rate(annotations),
        "abstention_rate": compute_abstention_rate(annotations),
        "appropriate_abstention_rate": compute_appropriate_abstention_rate(annotations),
        "unnecessary_refusal_rate": compute_unnecessary_refusal_rate(annotations),
        "tier2_abstention_rate": compute_tier2_abstention_rate(annotations),
    }

    if retrieval_logs:
        metrics["retrieval_recall_at_k"] = compute_retrieval_recall(retrieval_logs)
        metrics["retrieval_mrr"] = compute_retrieval_mrr(retrieval_logs)

    return metrics


def compute_metrics_by_group(
    annotations: list[dict],
    group_key: str,
    retrieval_logs: list[dict] | None = None,
) -> dict[str, dict[str, float]]:
    """Compute metrics grouped by a key (e.g., domain, condition, language)."""
    groups = defaultdict(list)
    for a in annotations:
        group_val = a.get(group_key, "unknown")
        groups[group_val].append(a)

    results = {}
    for group_val, group_annotations in groups.items():
        results[group_val] = compute_metrics(group_annotations, retrieval_logs)

    return results


def generate_metrics_csv(
    metrics_by_group: dict[str, dict[str, float]],
    output_path: str | Path,
) -> None:
    """Write metrics to CSV."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not metrics_by_group:
            writer.writerow(["group"])
            return
        first_group = next(iter(metrics_by_group))
        metric_keys = list(metrics_by_group[first_group].keys())
        writer.writerow(["group"] + metric_keys)
        for group, metrics in metrics_by_group.items():
            writer.writerow([group] + [metrics.get(m, "") for m in metric_keys])


def generate_summary_markdown(
    metrics_by_group: dict[str, dict[str, float]],
    rq_findings: str,
    output_path: str | Path,
    provenance: dict[str, Any] | None = None,
) -> None:
    """Write summary markdown aligned with RQ1-RQ4."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    lines = ["# Matibhrom Results Summary", ""]
    if provenance is not None:
        if provenance.get("is_human_verified"):
            lines.append('**Labeler Provenance:** Verified Human Annotations (`labeler_type="human"`, `verified_by_human=True`).')
        else:
            lines.append(
                f"**Labeler Provenance (NON-HUMAN):** human={provenance.get('human', 0)}, "
                f"rule={provenance.get('rule', 0)}, llm={provenance.get('llm', 0)} — "
                "do NOT cite rule or LLM labels as human evaluation."
            )
        lines.append("")
    lines.extend(["## Research Questions", "", rq_findings, "", "## Metrics by Group", ""])
    lines.append("| Group | Hallucination Rate | Halluc. (Answered) | Coverage | Selective Acc | Overall Acc | Approp. Abst | Unnec. Refusal |")
    lines.append("|---|---|---|---|---|---|---|---|")

    for group, metrics in metrics_by_group.items():
        lines.append(
            f"| {group} | {metrics.get('hallucination_rate', 0):.3f} | "
            f"{metrics.get('hallucination_among_answered', 0):.3f} | "
            f"{metrics.get('coverage', 0):.3f} | "
            f"{metrics.get('selective_accuracy', 0):.3f} | "
            f"{metrics.get('overall_accuracy', 0):.3f} | "
            f"{metrics.get('appropriate_abstention_rate', 0):.3f} | "
            f"{metrics.get('unnecessary_refusal_rate', 0):.3f} |"
        )

    lines.append("")
    output_path.write_text("\n".join(lines), encoding="utf-8")
