"""
Regression tests for Stage 3 Evaluator & Cluster-Aware Statistics (E1, E2, E4, E5, G5, G8).
"""

import numpy as np

from src.eval.matcher import (
    classify_generation_rule,
    extract_final_answer,
    is_abstention_response,
    normalize_text,
)
from src.eval.metrics import (
    compute_metrics,
    compute_retrieval_mrr,
    compute_retrieval_recall,
    deduplicate_retrieval_logs,
)
from src.eval.stats import adjust_p_values, cluster_bootstrap_ci, clustered_paired_test, mcnemar_test


def test_matcher_normalizes_digits_aliases_facts_and_rejects_hedges():
    # Bengali -> ASCII digit normalization
    item_num = {"gold_answer": "1972", "answer_type": "date"}
    res_bn_digits = classify_generation_rule(item_num, {"condition": "C1", "response": "উত্তর: ১৯৭২ সালে কার্যকর হয়।"})
    assert res_bn_digits["correctness"] == "correct"
    assert res_bn_digits["hallucination"] == "no"

    # Spelled-out number equivalence
    item_small = {"gold_answer": "4", "answer_type": "numeric"}
    res_spelled = classify_generation_rule(item_small, {"condition": "C1", "response": "চারটি"})
    assert res_spelled["correctness"] == "correct"

    # Word boundary prevents "4" matching "1947"
    res_false_num = classify_generation_rule(item_small, {"condition": "C1", "response": "১৯৪৭ সালে"})
    assert res_false_num["correctness"] == "incorrect"
    assert res_false_num["hallucination"] == "yes"

    # Hedge rejection on conflicting candidate numbers
    res_hedged = classify_generation_rule(item_small, {"condition": "C1", "response": "৪ অথবা ৫ হতে পারে"})
    assert res_hedged["correctness"] == "incorrect"
    assert res_hedged["hallucination"] == "yes"

    # Aliases and atomic gold_facts
    item_alias = {
        "gold_answer": "শাপলা",
        "gold_aliases": ["Nymphaea nouchali", "water lily"],
        "answer_type": "entity",
    }
    assert classify_generation_rule(item_alias, {"condition": "C1", "response": "Water lily"})["correctness"] == "correct"

    item_facts = {
        "gold_answer": "দীর্ঘ উত্তর",
        "gold_facts": ["১৬ ডিসেম্বর", "১৯৭১", "ঢাকা"],
        "answer_type": "procedure",
    }
    partial_res = classify_generation_rule(item_facts, {"condition": "C1", "response": "১৬ ডিসেম্বর এবং ১৯৭১"})
    assert partial_res["correctness"] == "partially_correct"
    assert partial_res["hallucination"] == "no"

    # Reasoning <think> block stripped before scoring
    assert extract_final_answer("<think>wrong guess</think>উত্তর: ঢাকা") == "ঢাকা"


def test_matcher_never_treats_errors_or_sorry_as_abstention():
    item = {"gold_answer": "ঢাকা", "answer_type": "entity"}
    assert is_abstention_response("[ত্রুটি: Timeout]") is False
    assert is_abstention_response("Sorry, an internal API error occurred.") is False

    crash_res = classify_generation_rule(item, {"condition": "C3", "response": "[ত্রুটি: Timeout]", "error": "Timeout"})
    assert crash_res["abstention_status"] == "none"
    assert crash_res["hallucination"] == "yes"


def test_matcher_separates_appropriate_abstention_from_unnecessary_refusal():
    item = {"gold_answer": "ঢাকা", "answer_type": "entity"}
    abstain_gen_c1 = {"condition": "C1", "response": "প্রমাণ অপর্যাপ্ত, তাই আমি উত্তর দিতে পারছি না।"}
    abstain_gen_c3 = {"condition": "C3", "response": "প্রমাণ অপর্যাপ্ত, তাই আমি উত্তর দিতে পারছি না।"}

    # C1 always has gold -> refusing is unnecessary refusal R
    r_c1 = classify_generation_rule(item, abstain_gen_c1)
    assert r_c1["error_type"] == "R"
    assert r_c1["abstention_status"] == "unnecessary"
    assert r_c1["correctness"] == "incorrect"

    # C3 when gold_retrieved=True -> unnecessary refusal R
    r_c3_gold = classify_generation_rule(item, abstain_gen_c3, retrieval_log={"gold_retrieved": True})
    assert r_c3_gold["error_type"] == "R"
    assert r_c3_gold["abstention_status"] == "unnecessary"

    # C3 when gold_retrieved=False -> appropriate abstention A
    r_c3_missing = classify_generation_rule(item, abstain_gen_c3, retrieval_log={"gold_retrieved": False})
    assert r_c3_missing["error_type"] == "A"
    assert r_c3_missing["abstention_status"] == "appropriate"
    assert r_c3_missing["correctness"] == "correct"

    # Verify joint metrics separate overall vs answered accuracy & refusal
    anns = [
        {"correctness": "incorrect", "hallucination": "no", "error_type": "R", "abstention_status": "unnecessary"},
        {"correctness": "correct", "hallucination": "no", "error_type": "A", "abstention_status": "appropriate"},
        {"correctness": "correct", "hallucination": "no", "error_type": "none", "abstention_status": "none"},
    ]
    m = compute_metrics(anns)
    assert m["coverage"] == pytest.approx(1 / 3)
    assert m["selective_accuracy"] == pytest.approx(1.0)
    assert m["overall_accuracy"] == pytest.approx(2 / 3)
    assert m["appropriate_abstention_rate"] == pytest.approx(1 / 3)
    assert m["unnecessary_refusal_rate"] == pytest.approx(1 / 3)


def test_retrieval_deduplication_and_mrr():
    logs = [
        {"item_id": "i1", "language": "bn", "gold_evidence_id": "ev1", "gold_retrieved": True, "retrieved": [{"rank": 2, "evidence_id": "ev1"}]},
        {"item_id": "i1", "language": "bn", "gold_evidence_id": "ev1", "gold_retrieved": True, "retrieved": [{"rank": 2, "evidence_id": "ev1"}]},  # duplicate
        {"item_id": "i2", "language": "bn", "gold_evidence_id": "ev2", "gold_retrieved": False, "retrieved": [{"rank": 1, "evidence_id": "dist"}]},
    ]
    deduped = deduplicate_retrieval_logs(logs)
    assert len(deduped) == 2
    assert compute_retrieval_recall(logs) == 0.5
    assert compute_retrieval_mrr(logs) == pytest.approx(0.25)


def test_clustered_paired_test_controls_false_positives_and_holm_adjusts():
    # Simulate 200 null Monte Carlo trials with strong intra-cluster correlation:
    # 15 clusters x 12 repeated observations per cluster (all sharing the exact same A vs B coin flip!)
    rng = np.random.default_rng(123)
    naive_false_positives = 0
    cluster_false_positives = 0
    n_trials = 150

    for _ in range(n_trials):
        pairs = []
        a_only = 0
        b_only = 0
        both = 0
        for c in range(15):
            # Null hypothesis: P(A=1,B=0) == P(A=0,B=1) == 0.25 at cluster level
            draw = rng.choice(["both", "a", "b", "neither"], p=[0.25, 0.25, 0.25, 0.25])
            va, vb = {"both": (1.0, 1.0), "a": (1.0, 0.0), "b": (0.0, 1.0), "neither": (0.0, 0.0)}[draw]
            for _rep in range(12):
                pairs.append((f"cluster_{c}", va, vb))
                if va == 1.0 and vb == 1.0:
                    both += 1
                elif va == 1.0 and vb == 0.0:
                    a_only += 1
                elif va == 0.0 and vb == 1.0:
                    b_only += 1
        if mcnemar_test(both, a_only, b_only)["significant"]:
            naive_false_positives += 1
        if clustered_paired_test(pairs, n_bootstrap=100)["significant"]:
            cluster_false_positives += 1

    # Naive row-level McNemar dramatically inflates false positives (> 40%) under clustering;
    # cluster-level paired testing stays close to nominal 5% alpha (<= 15% over 150 trials).
    assert naive_false_positives / n_trials > 0.40
    assert cluster_false_positives / n_trials < 0.15

    adj_holm = adjust_p_values([0.01, 0.04, 0.03], method="holm")
    assert adj_holm == pytest.approx([0.03, 0.06, 0.06])
    adj_bh = adjust_p_values([0.01, 0.04, 0.03], method="bh")
    assert adj_bh == pytest.approx([0.03, 0.04, 0.04])

    ci = cluster_bootstrap_ci(
        [{"group_key": "g1", "hallucination": "yes"}, {"group_key": "g1", "hallucination": "yes"}, {"group_key": "g2", "hallucination": "no"}],
        "hallucination",
    )
    assert ci["n_clusters"] == 2
    assert ci["small_n_warning"] is True


def test_cross_register_cosine_dispersion():
    from scripts.analyze_register_dispersion import compute_cross_register_cosine_stats

    items = [{"domain": "general"}, {"domain": "legal"}]
    bn = np.array([[1.0, 0.0], [1.0, 0.0]])
    bg = np.array([[1.0, 0.0], [0.0, 1.0]])
    res = compute_cross_register_cosine_stats(items, bn, bg)
    assert res["overall"]["mean_cosine"] == pytest.approx(0.5)
    assert res["by_domain"]["general"]["mean_cosine"] == pytest.approx(1.0)
    assert res["by_domain"]["legal"]["mean_cosine"] == pytest.approx(0.0)


import pytest  # noqa: E402
