# Matibhrom — Human Research Team Action Guide (`HUMAN-REQUIRED`)

This directory contains the worksheets and protocols for tasks that require genuine human domain/linguistic work and cannot be automated.

---

## Checklist of Human-Required Deliverables

| ID | Task | File / Tool | Minimum Requirement |
| :--- | :--- | :--- | :--- |
| **S1** | Rotate exposed `OPENROUTER_API_KEY` | OpenRouter Dashboard + `.env` | Revoke old key immediately; issue new key locally only. |
| **B1** | Replace 200 General-domain answer stubs | `human_handoff/general_evidence_todo.csv` | Supply 100–300 word verbatim contextual excerpts from each row's official `source_url` (never `prefix + gold_answer`). |
| **B3** | Adjudicate near-duplicate questions | `human_handoff/near_duplicate_review.csv` | Mark `keep` vs `remove` on pairs with Jaccard $\ge 0.80$; replace removed rows from `data/benchmark/reserve_items.jsonl`. |
| **B4** | Independent 2nd native-speaker Banglish review | `human_handoff/banglish_and_gold_review_todo.csv` | A reviewer **different from `author`** must verify every Banglish transliteration (`reviewer_id != author`, ISO `review_date_iso`). |
| **B5** | Gold answer normalization & medical/legal meaning check | `human_handoff/banglish_and_gold_review_todo.csv` | Shorten verbose numeric/date golds; populate pipe-separated `gold_aliases_pipe_sep` and atomic `gold_facts_pipe_sep`. |
| **B7** | Translate/verify 29 English-evidence Legal items | `data/benchmark/reserve_items.jsonl` (`non_bengali_evidence`) | Provide verified Bengali statutory excerpts if incorporating into main benchmark. |
| **B8** | Diversify distractor corpus | `scripts/compile_benchmark.py` / `data/benchmark/corpus.jsonl` | Replace templated distractors with genuine, non-overlapping domain excerpts matched in length to gold passages. |
| **H1** | Real human double-annotated pilot & main study | Streamlit UI (`src/annotation/app.py`) | Minimum 2 independent native Bengali annotators; pilot $\kappa \ge 0.70$; $200\text{--}300$ generations (25% overlap) for matcher validation. |

---

## Importing Completed Worksheets

Once the team fills `general_evidence_todo.csv` and `banglish_and_gold_review_todo.csv`:

```bash
python scripts/import_human_review.py \
  --evidence-csv human_handoff/general_evidence_todo.csv \
  --review-csv human_handoff/banglish_and_gold_review_todo.csv
```

Then verify the strict data quality gate:

```bash
python -m src.validate_data \
  --items data/benchmark/items.jsonl \
  --evidence data/benchmark/evidence.jsonl \
  --corpus data/benchmark/corpus.jsonl \
  --min-corpus 1000 \
  --strict-benchmark
```
