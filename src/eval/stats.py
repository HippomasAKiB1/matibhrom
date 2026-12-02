"""
Statistical analysis for Matibhrom.
"""

from typing import Any
import numpy as np
from scipy import stats
from statsmodels.formula.api import mixedlm
from statsmodels.tools.sm_exceptions import ConvergenceWarning
import warnings

warnings.filterwarnings("ignore", category=ConvergenceWarning)


def cohens_kappa(contingency_table: list[list[int]]) -> float:
    """
    Compute Cohen's kappa for agreement.

    Args:
        contingency_table: 2x2 table [[a,b],[c,d]] where
            a = both say yes
            b = rater1 yes, rater2 no
            c = rater1 no, rater2 yes
            d = both no

    Returns:
        Cohen's kappa
    """
    a, b, c, d = contingency_table[0][0], contingency_table[0][1], contingency_table[1][0], contingency_table[1][1]
    n = a + b + c + d
    if n == 0:
        return 0.0

    # Observed agreement
    po = (a + d) / n

    # Expected agreement
    p1_yes = (a + b) / n
    p2_yes = (a + c) / n
    pe = p1_yes * p2_yes + (1 - p1_yes) * (1 - p2_yes)

    if pe == 1:
        return 1.0

    kappa = (po - pe) / (1 - pe)
    return kappa


def mcnemar_test(both_correct: int, rater1_only: int, rater2_only: int) -> dict[str, Any]:
    """
    McNemar's test for paired comparisons.

    Args:
        both_correct: Both raters agree on correct
        rater1_only: Rater1 says correct, rater2 says incorrect
        rater2_only: Rater1 says incorrect, rater2 says correct

    Returns:
        Dictionary with statistic, p-value, and significance
    """
    # Handle edge cases
    if rater1_only + rater2_only == 0:
        return {"statistic": 0.0, "p_value": 1.0, "significant": False}

    # McNemar's chi-square test
    chi2 = (abs(rater1_only - rater2_only) - 1) ** 2 / (rater1_only + rater2_only)
    p_value = stats.chi2.sf(chi2, 1)

    return {
        "statistic": float(chi2),
        "p_value": float(p_value),
        "significant": bool(p_value < 0.05),
    }


def mixed_model_regression(
    data: list[dict],
    formula: str = "hallucination ~ register + domain + evidence_condition + model + register:evidence_condition + domain:evidence_condition + (1 | item)",
) -> dict[str, Any]:
    """
    Mixed-effects logistic regression.

    Args:
        data: List of dicts with keys matching formula variables
        formula: statsmodels formula string

    Returns:
        Dictionary with model results and convergence flag
    """
    try:
        model = mixedlm(formula, data, missing="drop")
        result = model.fit()

        return {
            "converged": result.converged,
            "aic": result.aic,
            "bic": result.bic,
            "llf": result.llf,
            "params": {k: v for k, v in zip(result.params.index, result.params)},
            "p_values": {k: v for k, v in zip(result.pvalues.index, result.pvalues)},
            "summary": result.summary().as_text(),
        }
    except Exception as e:
        return {
            "converged": False,
            "error": str(e),
            "fallback": True,
        }


def bootstrap_confidence_interval(
    values: list[float],
    n_bootstrap: int = 1000,
    confidence_level: float = 0.95,
) -> dict[str, float]:
    """
    Compute bootstrap confidence interval for a statistic.

    Args:
        values: List of values to resample
        n_bootstrap: Number of bootstrap samples
        confidence_level: Confidence level (0.95 = 95% CI)

    Returns:
        Dictionary with mean, std, lower, upper
    """
    if not values:
        return {"mean": 0.0, "std": 0.0, "lower": 0.0, "upper": 0.0}

    bootstrap_means = []
    for _ in range(n_bootstrap):
        sample = np.random.choice(values, size=len(values), replace=True)
        bootstrap_means.append(np.mean(sample))

    lower = np.percentile(bootstrap_means, (1 - confidence_level) / 2 * 100)
    upper = np.percentile(bootstrap_means, (1 + confidence_level) / 2 * 100)
    mean = np.mean(bootstrap_means)
    std = np.std(bootstrap_means)

    return {
        "mean": float(mean),
        "std": float(std),
        "lower": float(lower),
        "upper": float(upper),
    }


def cluster_bootstrap_ci(
    records: list[dict],
    value_key: str,
    positive_val: Any = "yes",
    cluster_key: str = "group_key",
    fallback_key: str = "item_id",
    n_bootstrap: int = 1000,
    confidence_level: float = 0.95,
    seed: int = 42,
) -> dict[str, Any]:
    """Cluster-aware bootstrap CI resampling document/item clusters rather than assuming row independence (E4)."""
    if not records:
        return {"mean": 0.0, "std": 0.0, "lower": 0.0, "upper": 0.0, "n_clusters": 0}

    from collections import defaultdict
    clusters: dict[str, list[float]] = defaultdict(list)
    for r in records:
        cid = str(r.get(cluster_key) or r.get(fallback_key) or r.get("generation_id") or id(r))
        val = 1.0 if r.get(value_key) == positive_val else 0.0
        clusters[cid].append(val)

    cluster_ids = sorted(clusters.keys())
    n_clusters = len(cluster_ids)
    cluster_sums = np.array([sum(clusters[c]) for c in cluster_ids], dtype=float)
    cluster_counts = np.array([len(clusters[c]) for c in cluster_ids], dtype=float)

    rng = np.random.default_rng(seed)
    boot_means = np.empty(n_bootstrap, dtype=float)
    for b in range(n_bootstrap):
        idx = rng.integers(0, n_clusters, size=n_clusters)
        tot_sum = float(cluster_sums[idx].sum())
        tot_cnt = float(cluster_counts[idx].sum())
        boot_means[b] = (tot_sum / tot_cnt) if tot_cnt > 0 else 0.0

    lower = float(np.percentile(boot_means, (1 - confidence_level) / 2 * 100))
    upper = float(np.percentile(boot_means, (1 + confidence_level) / 2 * 100))
    return {
        "mean": float(cluster_sums.sum() / cluster_counts.sum()),
        "std": float(np.std(boot_means)),
        "lower": lower,
        "upper": upper,
        "n_clusters": n_clusters,
        "small_n_warning": n_clusters < 20,
    }


def clustered_paired_test(
    pairs: list[tuple[str, float, float]],
    n_bootstrap: int = 1000,
    seed: int = 42,
) -> dict[str, Any]:
    """Cluster-aggregated paired test over `(cluster_id, outcome_a, outcome_b)` tuples (E4).

    Aggregates repeated observations (e.g., bn + banglish or items sharing `group_key`)
    to one paired difference per independent cluster, then runs a paired Wilcoxon /
    sign-flip cluster test and computes effect size + 95% cluster-bootstrap CI.
    """
    from collections import defaultdict
    if not pairs:
        return {
            "statistic": 0.0,
            "p_value": 1.0,
            "effect_diff": 0.0,
            "ci_lower": 0.0,
            "ci_upper": 0.0,
            "n_clusters": 0,
            "significant": False,
            "small_n_warning": True,
        }

    by_cluster_a: dict[str, list[float]] = defaultdict(list)
    by_cluster_b: dict[str, list[float]] = defaultdict(list)
    for cid, va, vb in pairs:
        by_cluster_a[cid].append(float(va))
        by_cluster_b[cid].append(float(vb))

    cids = sorted(by_cluster_a.keys())
    diffs = np.array([np.mean(by_cluster_a[c]) - np.mean(by_cluster_b[c]) for c in cids], dtype=float)
    n_clusters = len(cids)
    mean_diff = float(np.mean(diffs))

    rng = np.random.default_rng(seed)
    boot_diffs = np.empty(n_bootstrap, dtype=float)
    for b in range(n_bootstrap):
        sample = diffs[rng.integers(0, n_clusters, size=n_clusters)]
        boot_diffs[b] = float(np.mean(sample))
    ci_lower = float(np.percentile(boot_diffs, 2.5))
    ci_upper = float(np.percentile(boot_diffs, 97.5))

    non_zero = diffs[np.abs(diffs) > 1e-12]
    if len(non_zero) == 0:
        stat_val, p_val = 0.0, 1.0
    elif len(non_zero) < 10:
        # Exact paired sign test / permutation test for small cluster counts
        n_pos = int(np.sum(non_zero > 0))
        res = stats.binomtest(n_pos, len(non_zero), p=0.5, alternative="two-sided")
        stat_val, p_val = float(n_pos), float(res.pvalue)
    else:
        t_stat, p_val_raw = stats.ttest_1samp(diffs, 0.0)
        stat_val = float(t_stat)
        p_val = float(p_val_raw) if not np.isnan(p_val_raw) else 1.0

    return {
        "statistic": stat_val,
        "p_value": p_val,
        "effect_diff": mean_diff,
        "ci_lower": ci_lower,
        "ci_upper": ci_upper,
        "n_clusters": n_clusters,
        "significant": bool(p_val < 0.05),
        "small_n_warning": n_clusters < 20,
    }


def adjust_p_values(p_values: list[float], method: str = "holm") -> list[float]:
    """Multiple-comparison p-value adjustment (`holm` Holm-Bonferroni or `bh` Benjamini-Hochberg) (E4)."""
    n = len(p_values)
    if n == 0:
        return []
    indexed = sorted(enumerate(p_values), key=lambda x: x[1])
    adjusted = [0.0] * n
    if method == "holm":
        prev = 0.0
        for rank, (orig_idx, p) in enumerate(indexed):
            val = min(1.0, max(prev, p * (n - rank)))
            adjusted[orig_idx] = float(val)
            prev = val
    elif method == "bh":
        nxt = 1.0
        for rank_rev, (orig_idx, p) in enumerate(reversed(indexed)):
            rank = n - rank_rev
            val = min(nxt, p * n / rank)
            adjusted[orig_idx] = float(min(1.0, val))
            nxt = adjusted[orig_idx]
    else:
        raise ValueError(f"Unsupported multiple-testing method: {method!r} (choose 'holm' or 'bh')")
    return adjusted


def run_statistical_analysis(
    annotations_by_group: dict[str, list[dict]],
    formula: str | None = None,
) -> dict[str, Any]:
    """
    Run full statistical analysis pipeline.

    Args:
        annotations_by_group: Dict mapping group names to annotation lists
        formula: Custom regression formula (optional)

    Returns:
        Dictionary with all analysis results
    """
    results = {}

    # McNemar tests for paired comparisons (e.g., Standard Bangla vs Banglish)
    mcnemar_results = {}
    for group_name, group_data in annotations_by_group.items():
        # Create paired contingency table
        both_correct = 0
        rater1_only = 0
        rater2_only = 0

        for item_data in group_data:
            rater1 = item_data.get("rater1")
            rater2 = item_data.get("rater2")
            if rater1 is not None and rater2 is not None:
                if rater1 == "correct" and rater2 == "correct":
                    both_correct += 1
                elif rater1 == "correct" and rater2 == "incorrect":
                    rater1_only += 1
                elif rater1 == "incorrect" and rater2 == "correct":
                    rater2_only += 1

        mcnemar_results[group_name] = mcnemar_test(both_correct, rater1_only, rater2_only)

    results["mcnemar"] = mcnemar_results

    # Mixed model regression if data supports it
    if formula:
        # Flatten data for regression
        flat_data = []
        for group_name, group_data in annotations_by_group.items():
            for item_data in group_data:
                flat_data.append({
                    **item_data,
                    "group": group_name,
                    "register": item_data.get("register", "bn"),
                    "domain": item_data.get("domain", "general"),
                    "evidence_condition": item_data.get("condition", "C0"),
                    "model": item_data.get("model", "dummy"),
                })

        results["mixed_model"] = mixed_model_regression(flat_data, formula)

    return results