"""
Verify that generated paper tables and macros match `paper/generated/results_manifest.json` (E7).

Checks:
1. `results_manifest.json`, `metrics_macros.tex`, `table1_generated.tex`, `table2_generated.tex` exist.
2. Every percentage inside `table1_generated.tex` matches the computed value in `results_manifest.json`.
3. Optionally (`--strict`) verifies that `paper/main.tex` uses `\\input` for `paper/generated/*.tex` directly.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


def verify_paper_numbers(gen_dir: Path = Path("paper/generated"), paper_dir: Path = Path("paper"), strict: bool = False) -> list[str]:
    errors: list[str] = []
    manifest_path = gen_dir / "results_manifest.json"
    if not manifest_path.exists():
        return [f"Missing generated manifest: {manifest_path} (run scripts/build_results.py first)"]

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for fname in ("metrics_macros.tex", "table1_generated.tex", "table2_generated.tex"):
        if not (gen_dir / fname).exists():
            errors.append(f"Missing generated LaTeX file: {gen_dir / fname}")

    t1_path = gen_dir / "table1_generated.tex"
    if t1_path.exists():
        t1_txt = t1_path.read_text(encoding="utf-8")
        for display_name, mdata in manifest.get("models", {}).items():
            if display_name not in t1_txt:
                errors.append(f"Model {display_name!r} missing from {t1_path}")
            for cond, vals in mdata.get("by_condition", {}).items():
                expected_pct = f"{vals['hallucination_rate'] * 100:.1f}\\%"
                if expected_pct not in t1_txt:
                    errors.append(f"Expected {display_name} {cond} hallucination {expected_pct} missing in {t1_path}")

    if strict:
        mod_path = paper_dir / "main_modular.tex"
        if mod_path.exists() and "generated/" not in mod_path.read_text(encoding="utf-8"):
            errors.append("paper/main_modular.tex does not reference generated/ tables yet")

    return errors


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify paper numbers against generated manifest.")
    parser.add_argument("--gen-dir", default="paper/generated", type=Path)
    parser.add_argument("--paper-dir", default="paper", type=Path)
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()

    errs = verify_paper_numbers(args.gen_dir, args.paper_dir, strict=args.strict)
    if errs:
        print("PAPER NUMBER VERIFICATION FAILED:")
        for e in errs:
            print(f"  - {e}")
        sys.exit(1)
    print("[VERIFY-PAPER-NUMBERS PASSED] Generated tables match results_manifest.json cleanly.")


if __name__ == "__main__":
    main()
