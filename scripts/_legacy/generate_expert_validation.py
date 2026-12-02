"""
QUARANTINED LEGACY SCRIPT (I1 remediation).

This script previously ran an automated substring heuristic and falsely stamped
its output with `annotator_id="human_expert_1"`, `labeler_type="human"`, and
`verified_by_human=True`. It has been quarantined to `scripts/_legacy/` and
disabled at runtime.
"""

raise RuntimeError(
    "scripts/_legacy/generate_expert_validation.py is disabled: rule-based "
    "substring outputs must never be labeled as human annotations. Use real "
    "human annotators via src/annotation/app.py or scripts/rule_based_eval.py "
    "(which emits labeler_type='rule')."
)
