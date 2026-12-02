# Reproducibility Guide — Matibhrom

This document records the exact commands, environment constraints, and verification gates needed to reproduce Matibhrom artifacts cleanly from versioned files.

## 1. Supported Environment (`T5`)
- **Recommended Python:** Python **3.11–3.13** (also tested on Python 3.14 Windows with `faiss-cpu>=1.8`, `torch>=2.3`, `sentence-transformers>=3.0`).
- **Install dependencies:**
  ```bash
  pip install -e .[dev]
  ```
- **API Keys (`S1`):** Place secrets only in a local gitignored `.env` file (never bundled into zips or Docker images). Run `python scripts/secret_scan.py --root .` before any commit or archive build.

## 2. Offline Verification & Test Suite
```bash
python -m pytest -v
python scripts/ci_smoke.py
python scripts/check_prompt_parity.py
python scripts/secret_scan.py --root .
```

## 3. Benchmark Compilation & Strict Validation
```bash
python scripts/compile_benchmark.py
python scripts/make_splits.py --items data/benchmark/items.jsonl --out-dir data/splits
python -m src.validate_data --items data/benchmark/items.jsonl --evidence data/benchmark/evidence.jsonl --corpus data/benchmark/corpus.jsonl --min-corpus 1000
```
Add `--strict-benchmark` once all `HUMAN-REQUIRED` items (`B1` General evidence passages, `B4` independent Banglish review) are imported via `scripts/import_human_review.py`.

## 4. Controlled Experiment Execution (`G11`)
- Freeze/verify locks before running `test`:
  ```bash
  python -m src.runner.run \
    --config configs/experiments.yaml \
    --models configs/models.yaml \
    --rag-config configs/rag.yaml \
    --budget-config configs/budget.yaml \
    --run-id <RUN_ID> \
    --split test \
    --items data/benchmark/items.jsonl \
    --evidence data/benchmark/evidence.jsonl \
    --corpus data/benchmark/corpus.jsonl \
    --fresh-cache \
    --unlock-test
  ```
- Deterministic repeatability check:
  ```bash
  python scripts/check_reproducibility.py --model-id ollama/gemma3:4b --n 20
  ```

## 5. Reproducible Paper Tables (`E7`) & PDF Compilation
```bash
python scripts/build_results.py --run-set configs/run_manifest.yaml
python scripts/verify_paper_numbers.py
python scripts/build_paper_and_qa.py
```
