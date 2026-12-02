"""
Matibhrom experiment runner CLI (G6-G11, G15 remediation).

Usage:
    python -m src.runner.run \
      --config configs/experiments.yaml \
      --models configs/models.yaml \
      --rag-config configs/rag.yaml \
      --budget-config configs/budget.yaml \
      --run-id main_v1 \
      --split test \
      --resume \
      --unlock-test
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Prevent Windows OpenMP CRT allocator collision between PyTorch and FAISS:
os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"

import yaml

from src.budget import BudgetExceededError, check_budget, load_pricing
from src.hashing import hash_config, hash_corpus, hash_model_version
from src.model_adapters import get_adapter_class
from src.prompts.builder import PromptBuilder
from src.rag.retriever import Retriever
from src.runner.cache import GenerationCache
from src.runner.generate import GenerationRunner
from src.runner.locks import write_lock_atomic
from src.runner.logging_utils import get_logger, setup_logging
from src.schema_version import SCHEMA_VERSION
from src.validate_data import validate_artifact

logger = get_logger(__name__)


def load_models_config(path: str | Path) -> list[dict]:
    path = Path(path)
    with open(path, encoding="utf-8") as f:
        config = yaml.safe_load(f)
    return config.get("models", [])


def load_experiment_config(path: str | Path) -> dict:
    path = Path(path)
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def check_disk_space(target_dir: Path, min_free_pct: float = 20.0) -> str | None:
    """Cross-platform disk usage check via shutil.disk_usage (G15)."""
    target_dir.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(target_dir)
    if usage.total <= 0:
        return None
    free_pct = (usage.free / usage.total) * 100.0
    if free_pct < min_free_pct:
        return f"Disk space below {min_free_pct:.0f}% on {target_dir}: {free_pct:.1f}% free"
    return None


def compute_current_lock_payloads(
    config_paths: list[str],
    prompt_dir: str | Path,
    models_config: list[dict],
    corpus_path: str | Path,
    rag_config_path: str | Path = "configs/rag.yaml",
) -> dict[str, Any]:
    """Compute canonical hashes for config, prompts, models, and corpus."""
    config_hash = hash_config(config_paths)
    prompt_hashes = PromptBuilder(prompt_dir).get_template_hashes()

    model_locks = []
    for m in models_config:
        adapter_cls = get_adapter_class(m["adapter"])
        params = dict(m.get("params", {}))
        resolved_ver = hash_model_version(m["id"], m.get("revision", "main"))
        try:
            adapter = adapter_cls(model_id=m["id"], params=params)
            if hasattr(adapter, "resolve_model_version"):
                resolved_ver = str(adapter.resolve_model_version())
        except Exception as exc:
            logger.debug(f"Model version lookup fallback for {m['id']}: {exc}")
        model_locks.append(
            {
                "id": m["id"],
                "revision": m.get("revision", "main"),
                "version": resolved_ver,
            }
        )

    rag_config = load_experiment_config(rag_config_path) if Path(rag_config_path).exists() else {}
    chunk_config = {
        "chunk_size": rag_config.get("chunk_size", 384),
        "chunk_overlap": rag_config.get("chunk_overlap", 64),
    }
    corpus_hash = hash_corpus(
        str(corpus_path),
        chunk_config,
        rag_config.get("embedding_model", "BAAI/bge-m3"),
    )

    return {
        "CONFIG_LOCK.json": {"hash": config_hash, "paths": config_paths},
        "PROMPT_LOCK.json": prompt_hashes,
        "MODEL_LOCK.json": model_locks,
        "CORPUS_LOCK.json": {"hash": corpus_hash, "corpus": str(corpus_path)},
    }


def verify_locks(
    current_payloads: dict[str, Any],
    locks_root: str | Path = "locks",
) -> list[str]:
    """Verify current config/prompt/model/corpus hashes against committed repo locks (G11)."""
    root = Path(locks_root)
    if not root.exists():
        return [f"Locks directory '{root}' does not exist; freeze locks before test runs."]

    mismatches: list[str] = []
    for fname, expected_obj in current_payloads.items():
        lock_file = root / fname
        if not lock_file.exists():
            mismatches.append(f"Missing lock file: {lock_file}")
            continue
        try:
            recorded = json.loads(lock_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            mismatches.append(f"Invalid JSON in {lock_file}: {exc}")
            continue

        if fname == "CONFIG_LOCK.json":
            if recorded.get("hash") != expected_obj.get("hash"):
                mismatches.append(
                    f"CONFIG_LOCK mismatch: locked={recorded.get('hash')} vs current={expected_obj.get('hash')}"
                )
        elif fname == "CORPUS_LOCK.json":
            if recorded.get("hash") != expected_obj.get("hash"):
                mismatches.append(
                    f"CORPUS_LOCK mismatch: locked={recorded.get('hash')} vs current={expected_obj.get('hash')}"
                )
        elif fname == "PROMPT_LOCK.json":
            if recorded != expected_obj:
                mismatches.append("PROMPT_LOCK mismatch: prompt templates changed since lock.")
        elif fname == "MODEL_LOCK.json":
            locked_by_id = {m["id"]: m for m in recorded if isinstance(m, dict) and "id" in m}
            for m in expected_obj:
                if m["id"] not in locked_by_id:
                    mismatches.append(f"MODEL_LOCK missing selected model '{m['id']}'")
                elif locked_by_id[m["id"]].get("version") != m.get("version"):
                    mismatches.append(
                        f"MODEL_LOCK version/digest mismatch for '{m['id']}': "
                        f"locked={locked_by_id[m['id']].get('version')} vs current={m.get('version')}"
                    )
    return mismatches


def create_locks(
    run_id: str,
    config_paths: list[str],
    prompt_dir: str | Path,
    models_config: list[dict],
    output_dir: str | Path,
    corpus_path: str | Path = "data/dummy/corpus.jsonl",
    rag_config_path: str | Path = "configs/rag.yaml",
    update_repo_locks: bool = False,
) -> dict[str, Any]:
    """Create valid JSON lock files in run outputs (and optionally repo `locks/`)."""
    locks_dir = Path(output_dir) / run_id / "locks"
    locks_dir.mkdir(parents=True, exist_ok=True)
    payloads = compute_current_lock_payloads(
        config_paths, prompt_dir, models_config, corpus_path, rag_config_path=rag_config_path
    )

    for fname, obj in payloads.items():
        run_lock = locks_dir / fname
        if not run_lock.exists():
            write_lock_atomic(run_lock, json.dumps(obj, indent=2))

    if update_repo_locks:
        repo_locks = Path("locks")
        repo_locks.mkdir(exist_ok=True)
        for fname, obj in payloads.items():
            (repo_locks / fname).write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")

    return payloads


def _get_git_commit() -> str:
    try:
        out = subprocess.check_output(["git", "rev-parse", "HEAD"], stderr=subprocess.DEVNULL, text=True)
        return out.strip()
    except Exception:
        return "unknown"


def _get_ollama_version() -> str | None:
    try:
        out = subprocess.check_output(["ollama", "--version"], stderr=subprocess.STDOUT, text=True, timeout=3)
        return out.strip()
    except Exception:
        return None


def write_run_manifest(
    run_dir: Path,
    run_id: str,
    split: str,
    lock_payloads: dict[str, Any],
    generations: list[Any],
    runner: GenerationRunner,
    use_cache: bool,
) -> Path:
    """Write reproducible execution manifest `outputs/<run_id>/run_manifest.json` (G11)."""
    cuda_avail = False
    try:
        import torch
        cuda_avail = bool(torch.cuda.is_available())
    except ImportError:
        pass

    manifest = {
        "run_id": run_id,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "schema_version": SCHEMA_VERSION,
        "split": split,
        "git_commit": _get_git_commit(),
        "environment": {
            "os": platform.platform(),
            "python": platform.python_version(),
            "cpu_count": os.cpu_count(),
            "cuda_available": cuda_avail,
            "ollama_version": _get_ollama_version(),
        },
        "hashes": {
            "config_hash": lock_payloads["CONFIG_LOCK.json"]["hash"],
            "corpus_hash": lock_payloads["CORPUS_LOCK.json"]["hash"],
            "prompt_hashes": lock_payloads["PROMPT_LOCK.json"],
            "model_versions": lock_payloads["MODEL_LOCK.json"],
        },
        "cache": {
            "enabled": use_cache,
            "hits": runner.cache_hits,
        },
        "counts": {
            "total_returned": len(generations),
            "newly_generated": runner.generated_count,
            "failures": runner.failed_count,
            "warnings": runner.warning_count,
            "truncated_input": sum(1 for g in generations if getattr(g, "truncated_input", False)),
            "output_truncated": sum(1 for g in generations if getattr(g, "output_truncated", False)),
            "language_drift": sum(1 for g in generations if getattr(g, "language_drift", False)),
        },
    }
    manifest_path = run_dir / "run_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest_path


def pre_flight_checks(
    items_path: Path,
    evidence_path: Path,
    corpus_path: Path,
    budget_config: Path,
    split: str,
    freeze_test: bool,
    unlocked: bool = False,
    min_corpus_passages: int = 1000,
    selected_models: list[dict] | None = None,
    output_dir: Path = Path("outputs"),
    verify_test_locks: bool = True,
    lock_payloads: dict[str, Any] | None = None,
) -> None:
    """Run all pre-flight checks before generation starts."""
    errors = []

    validation_min = min(10, min_corpus_passages)
    validation_errors = validate_artifact(items_path, evidence_path, corpus_path, min_corpus_passages=validation_min)
    if validation_errors:
        errors.extend(validation_errors)

    corpus_raw = []
    with open(corpus_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                corpus_raw.append(json.loads(line))
    if len(corpus_raw) < min_corpus_passages and split == "test":
        errors.append(f"Corpus has {len(corpus_raw)} passages, minimum is {min_corpus_passages} for test split")

    try:
        load_pricing(budget_config)
        check_budget(budget_config, 0.0)
    except BudgetExceededError as e:
        errors.append(f"Budget exceeded: {e}")

    disk_err = check_disk_space(output_dir, min_free_pct=20.0)
    if disk_err:
        errors.append(disk_err)

    target_models = selected_models if selected_models is not None else load_models_config("configs/models.yaml")
    for model in target_models:
        if model.get("adapter") in ("vllm", "hf") and model.get("revision") == "main" and split == "test":
            errors.append(f"Model {model['id']} has revision 'main' - pin to SHA before test split")

    if split == "test" and freeze_test and not unlocked:
        unlock_env = os.environ.get("MATIBHROM_UNLOCK_TEST", "0")
        if unlock_env != "1":
            errors.append("Test split is frozen. Unlock with MATIBHROM_UNLOCK_TEST=1 --unlock-test")

    if split == "test" and verify_test_locks and lock_payloads is not None:
        errors.extend(verify_locks(lock_payloads))

    if errors:
        print("=" * 60)
        print("PRE-FLIGHT CHECKS FAILED")
        print("=" * 60)
        for e in errors:
            print(f"  - {e}")
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="Matibhrom Experiment Runner")
    parser.add_argument("--config", required=True, help="Experiment config path")
    parser.add_argument("--models", required=True, help="Models config path")
    parser.add_argument("--rag-config", required=True, help="RAG config path")
    parser.add_argument("--budget-config", required=True, help="Budget config path")
    parser.add_argument("--run-id", required=True, help="Run ID")
    parser.add_argument("--split", default="test", choices=["dev", "test"])
    parser.add_argument("--conditions", help="Comma list of conditions")
    parser.add_argument("--models-filter", help="Comma list of model IDs")
    parser.add_argument("--items", default="data/dummy/items.jsonl", help="Items jsonl path")
    parser.add_argument("--evidence", default="data/dummy/evidence.jsonl", help="Evidence jsonl path")
    parser.add_argument("--corpus", default="data/dummy/corpus.jsonl", help="Corpus jsonl path")
    parser.add_argument("--min-corpus-passages", type=int, default=None, help="Minimum corpus passages required")
    parser.add_argument("--limit", type=int, help="Run only first N items")
    parser.add_argument("--per-domain-limit", type=int, default=None, help="Run first N items per domain")
    parser.add_argument("--resume", action="store_true", help="Resume from existing generations")
    parser.add_argument("--dry-run", action="store_true", help="Print planned calls without running")
    parser.add_argument("--unlock-test", action="store_true", help="Unlock frozen test split")
    parser.add_argument("--update-locks", action="store_true", help="Write/update committed repo locks/ before running")
    parser.add_argument("--no-cache", action="store_true", help="Disable cache reads")
    parser.add_argument("--fresh-cache", action="store_true", help="Use an isolated fresh cache DB for this run")
    parser.add_argument("--workers", type=int, default=1, help="Concurrency level")
    parser.add_argument("--check-budget", action="store_true", help="Estimate cost and exit")
    parser.add_argument("--bitwise-reproducible", action="store_true", help="Enable bitwise reproducible mode")

    args = parser.parse_args()
    setup_logging()
    logger.info(f"Starting Matibhrom runner: {args.run_id}")

    exp_config = load_experiment_config(args.config)
    models_config = load_models_config(args.models)
    rag_config = load_experiment_config(args.rag_config)

    conditions = args.conditions.split(",") if args.conditions else exp_config.get("conditions", ["C0", "C1", "C2", "C3"])
    models_filter = args.models_filter.split(",") if args.models_filter else exp_config.get("models", [])
    split = args.split

    selected_models = [m for m in models_config if m["id"] in models_filter and m.get("enabled", True)]
    if not selected_models:
        logger.error("No models selected")
        sys.exit(1)

    output_dir = Path(exp_config.get("output_dir", "outputs"))
    prompt_dir = exp_config.get("prompt_dir", "configs/prompts")
    config_paths = [args.config, args.models, args.rag_config, args.budget_config]

    lock_payloads = compute_current_lock_payloads(
        config_paths,
        prompt_dir,
        selected_models,
        args.corpus,
        rag_config_path=args.rag_config,
    )
    if args.update_locks:
        repo_locks = Path("locks")
        repo_locks.mkdir(exist_ok=True)
        for fname, obj in lock_payloads.items():
            (repo_locks / fname).write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")

    min_corpus = args.min_corpus_passages if args.min_corpus_passages is not None else (1000 if split == "test" else 10)
    pre_flight_checks(
        items_path=Path(args.items),
        evidence_path=Path(args.evidence),
        corpus_path=Path(args.corpus),
        budget_config=Path(args.budget_config),
        split=split,
        freeze_test=exp_config.get("freeze_test", True),
        unlocked=args.unlock_test,
        min_corpus_passages=min_corpus,
        selected_models=selected_models,
        output_dir=output_dir,
        verify_test_locks=(split == "test" and not args.dry_run and not args.check_budget),
        lock_payloads=lock_payloads,
    )

    run_dir = output_dir / args.run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    from src.schema import Item
    from src.validate_data import load_jsonl

    items = [Item.model_validate(r) for r in load_jsonl(Path(args.items))]
    items = [i for i in items if i.split == split]
    if args.per_domain_limit:
        from collections import defaultdict
        by_dom = defaultdict(list)
        for itm in items:
            by_dom[itm.domain].append(itm)
        stratified = []
        for dom in ["general", "medical", "legal"]:
            stratified.extend(by_dom[dom][: args.per_domain_limit])
        items = stratified
    elif args.limit:
        items = items[: args.limit]

    prompt_builder = PromptBuilder(prompt_dir)
    cache_path = (
        run_dir / "cache" / "fresh_cache.db"
        if args.fresh_cache
        else output_dir / "cache" / "cache.db"
    )
    if args.fresh_cache and cache_path.exists():
        cache_path.unlink()
    cache = GenerationCache(cache_path)

    retriever = None
    if any(c in conditions for c in ["C1", "C2", "C3"]):
        corpus_p = Path(args.corpus)
        target_idx_dir = run_dir / "retrieval" / "index"
        shared_idx_dir = output_dir / "benchmark_v1" / "retrieval" / "index"
        if not target_idx_dir.exists() and shared_idx_dir.exists():
            shutil.copytree(shared_idx_dir, target_idx_dir)
            logger.info(f"Reused pre-built benchmark index from {shared_idx_dir}")
        retriever = Retriever(
            corpus_path=corpus_p,
            index_dir=target_idx_dir,
            embedding_model=rag_config.get("embedding_model", "BAAI/bge-m3"),
            top_k=rag_config.get("top_k", 5),
            chunk_size=rag_config.get("chunk_size", 384),
            chunk_overlap=rag_config.get("chunk_overlap", 64),
        )

    runner = GenerationRunner(
        run_id=args.run_id,
        items=items,
        languages=exp_config.get("languages", ["bn", "banglish"]),
        conditions=conditions,
        models=selected_models,
        prompt_builder=prompt_builder,
        cache=cache,
        retriever=retriever,
        output_dir=output_dir,
        workers=args.workers,
        use_cache=not args.no_cache,
        config_hash=lock_payloads["CONFIG_LOCK.json"]["hash"],
    )

    create_locks(
        args.run_id,
        config_paths,
        prompt_dir,
        selected_models,
        output_dir,
        corpus_path=args.corpus,
        rag_config_path=args.rag_config,
    )

    if args.check_budget:
        load_pricing(args.budget_config)
        n_generations = len(items) * len(exp_config.get("languages", ["bn", "banglish"])) * len(conditions) * len(selected_models)
        projected_cost = n_generations * 0.01
        try:
            check_budget(args.budget_config, projected_cost)
            print(f"Budget OK: projected ${projected_cost:.2f} for {n_generations} generations")
        except BudgetExceededError as e:
            print(f"Budget exceeded: {e}")
            sys.exit(1)
        return

    if args.dry_run:
        n_languages = len(exp_config.get("languages", ["bn", "banglish"]))
        print(f"Dry run: {len(items)} items x {n_languages} languages x {len(conditions)} conditions x {len(selected_models)} models")
        print(f"Conditions: {conditions}")
        print(f"Models: {[m['id'] for m in selected_models]}")
        return

    try:
        generations = runner.generate_all()
        from src.io_atomic import flush_writer
        flush_writer(run_dir / "generations" / "generations.jsonl")
        manifest_path = write_run_manifest(
            run_dir, args.run_id, split, lock_payloads, generations, runner, use_cache=not args.no_cache
        )
        logger.info(f"Generation complete: {len(generations)} generations; manifest={manifest_path}")
    finally:
        cache.close()


if __name__ == "__main__":
    main()
