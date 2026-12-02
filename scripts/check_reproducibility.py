"""
Determinism / reproducibility checker for Matibhrom (G3 remediation).

Runs a set of N prompts (default 20) twice with cache disabled (`temperature=0.0`,
`seed=42`) and reports the exact byte-identical response rate per model.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.model_adapters import get_adapter_class
from src.prompts.builder import PromptBuilder
from src.runner.run import load_models_config
from src.schema import Item
from src.validate_data import load_jsonl


def evaluate_reproducibility(adapter: Any, prompts: list[str]) -> dict[str, Any]:
    """Generate each prompt twice and measure exact byte-identical rate."""
    if not prompts:
        return {"n_prompts": 0, "n_identical": 0, "byte_identical_rate": 0.0, "mismatches": []}

    identical = 0
    mismatches: list[dict[str, Any]] = []
    for idx, prompt in enumerate(prompts):
        r1 = adapter.generate(prompt)
        r2 = adapter.generate(prompt)
        if not r1.error and not r2.error and r1.text == r2.text:
            identical += 1
        else:
            mismatches.append(
                {
                    "index": idx,
                    "error_1": r1.error,
                    "error_2": r2.error,
                    "len_1": len(r1.text),
                    "len_2": len(r2.text),
                }
            )
    return {
        "n_prompts": len(prompts),
        "n_identical": identical,
        "byte_identical_rate": round(identical / len(prompts), 4),
        "mismatches": mismatches,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Check deterministic byte-identical repeatability per model.")
    parser.add_argument("--models-config", default="configs/models.yaml")
    parser.add_argument("--model-id", required=True)
    parser.add_argument("--items", default="data/splits/dev.jsonl")
    parser.add_argument("--n", type=int, default=20)
    parser.add_argument("--json-out")
    args = parser.parse_args()

    models = {m["id"]: m for m in load_models_config(args.models_config)}
    if args.model_id not in models:
        print(f"Unknown model_id: {args.model_id}", file=sys.stderr)
        sys.exit(1)

    mcfg = models[args.model_id]
    params = dict(mcfg.get("params", {}))
    params["max_input_tokens"] = mcfg.get("max_input_tokens", 4096)
    adapter = get_adapter_class(mcfg["adapter"])(model_id=mcfg["id"], params=params)

    raw_items = load_jsonl(Path(args.items))[: args.n]
    builder = PromptBuilder("configs/prompts")
    prompts = [builder.build_prompt(Item.model_validate(it), "bn", "C0")[0] for it in raw_items]

    report = evaluate_reproducibility(adapter, prompts)
    report["model_id"] = args.model_id
    adapter.unload()

    print(
        f"[Reproducibility] model={args.model_id}: "
        f"{report['n_identical']}/{report['n_prompts']} byte-identical "
        f"({report['byte_identical_rate']:.2%})"
    )
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
