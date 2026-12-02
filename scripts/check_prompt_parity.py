"""
Verify structural and instructional parity between Bangla (`bn`) and Banglish
(`banglish`) prompt templates across C0-C3 (G13 remediation).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

EXPECTED_PAIRS = [
    ("c0_no_evidence_bn.txt", "c0_no_evidence_banglish.txt", {"{question}"}),
    ("c1_oracle_bn.txt", "c1_oracle_banglish.txt", {"{evidence}", "{question}"}),
    ("c2_rag_bn.txt", "c2_rag_banglish.txt", {"{retrieved_context}", "{question}"}),
    ("c3_rag_abstention_bn.txt", "c3_rag_abstention_banglish.txt", {"{abstention_phrase}", "{retrieved_context}", "{question}"}),
]

SHORT_BN = "সংক্ষেপে সরাসরি সঠিক উত্তর দাও"
SHORT_BG = "shonkhepe shorasori shothik uttor dao"


def check_prompt_parity(prompt_dir: str | Path = "configs/prompts") -> list[str]:
    pdir = Path(prompt_dir)
    errors: list[str] = []

    for bn_name, bg_name, expected_vars in EXPECTED_PAIRS:
        bn_path = pdir / bn_name
        bg_path = pdir / bg_name
        if not bn_path.exists():
            errors.append(f"Missing prompt template: {bn_path}")
            continue
        if not bg_path.exists():
            errors.append(f"Missing prompt template: {bg_path}")
            continue

        bn_txt = bn_path.read_text(encoding="utf-8").strip()
        bg_txt = bg_path.read_text(encoding="utf-8").strip()

        bn_vars = set(re.findall(r"\{[a-zA-Z0-9_]+\}", bn_txt))
        bg_vars = set(re.findall(r"\{[a-zA-Z0-9_]+\}", bg_txt))

        if bn_vars != expected_vars:
            errors.append(f"{bn_name}: placeholders {bn_vars} != expected {expected_vars}")
        if bg_vars != expected_vars:
            errors.append(f"{bg_name}: placeholders {bg_vars} != expected {expected_vars}")

        # Verify section structure / newline block count parity
        bn_blocks = len([b for b in bn_txt.split("\n\n") if b.strip()])
        bg_blocks = len([b for b in bg_txt.split("\n\n") if b.strip()])
        if bn_blocks != bg_blocks:
            errors.append(f"Block count mismatch {bn_name} ({bn_blocks}) vs {bg_name} ({bg_blocks})")

        # Verify concise short-answer instruction parity across all conditions & registers
        if SHORT_BN not in bn_txt:
            errors.append(f"{bn_name} missing standardized concise instruction '{SHORT_BN}'")
        if SHORT_BG.lower() not in bg_txt.lower():
            errors.append(f"{bg_name} missing standardized concise instruction '{SHORT_BG}'")

    return errors


def main() -> None:
    errors = check_prompt_parity()
    if errors:
        print("PROMPT PARITY CHECK FAILED:")
        for e in errors:
            print(f"  - {e}")
        sys.exit(1)
    print("[PROMPT-PARITY PASSED] All C0-C3 bn/banglish templates share identical structure and constraints.")


if __name__ == "__main__":
    main()
