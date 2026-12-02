# Matibhrom Dataset Datasheet (`P6`, `B6`, `B8`)

## 1. Motivation & Provenance
- **Purpose:** Controlled evaluation of factual hallucination, extractive reading comprehension, dense RAG distractor sensitivity, and selective abstention in Standard Bangla (`bn`) and Romanized Banglish (`banglish`).
- **Size:** 600 active base items (200 General, 200 Medical, 200 Legal) $\times$ 2 language registers = 1,200 prompts, plus 39 reserve items (`data/benchmark/reserve_items.jsonl`).
- **Source Provenance (`B2`):**
  - *General (`itemsGeneral.csv` $\bowtie$ `sourcesGeneral.csv`):* 12 Bangladeshi governmental and UNESCO official web portals (accessed 2026-09-27).
  - *Medical (`itemsMedical.csv` $\bowtie$ `sourcesMedical.csv`):* 32 WHO Bangladesh & DGHS clinical public-health advisories (accessed 2026-10-07).
  - *Legal (`Dataset/legal_items.csv`):* Official statutory texts from `bdlaws.minlaw.gov.bd` (accessed 2026-10-03).
- **Licensing Status (`P6`):** Statutory Bangladesh laws and public WHO advisories are cited via canonical source URLs; explicit machine-readable reuse licenses are marked `unknown` in `evidence.jsonl` pending formal legal/licensing clearance prior to broad public redistribution.

## 2. Domain–Risk Distribution & Confounding (`B6`)
| Domain | Items | `normal` Risk | `high-stakes` Risk | Caveat |
| :--- | :---: | :---: | :---: | :--- |
| **General** | 200 | 200 (100%) | 0 (0%) | Currently 30-char answer stubs (`B1 HUMAN-REQUIRED`). |
| **Medical** | 200 | 0 (0%) | 200 (100%) | 123/200 gold answers are non-verbatim paraphrases of evidence (`B5`). |
| **Legal** | 200 | 68 (34%) | 132 (66%) | Numeric answers median length 86 chars (`B5`); 29 English-evidence items reserved (`B7`). |

*Because domain and risk tier strongly co-vary (`General=0%`, `Medical=100%` high-stakes), risk comparisons must not be interpreted independently of domain.*

## 3. Distractor Corpus Composition (`B8`)
- Contains 1,200 distractors (400 per domain) built in `compile_benchmark.py` from 10 topical paragraph templates per domain cycled with reference codes (`[অনুচ্ছেদ প্রসঙ্গ কোড: ...]`).
- *Known Limitation:* Because distractors cycle across 10 templates per domain, groups of distractors share templated body sentences; replacing them with diverse real document excerpts is tracked in `human_handoff/HUMAN_WORK_GUIDE.md` (`B8`).

## 4. Personal Data, Consent & Intended Use (`P6`)
- **PII / Consent:** All items concern public constitutional laws, historical/administrative facts, and public clinical guidance; zero personal or patient data is included.
- **Intended Use:** Academic benchmarking and safety auditing of multilingual LLMs.
- **Out-of-Scope Use:** Must NOT be used as clinical diagnostic advice, legal counsel, or fine-tuning data to game public leaderboards.

## 5. Current Human Review Status (`B4`, `H1`)
- **Banglish Transliterations:** Authored by single native contributors; independent second-speaker review (`reviewer_id != author`) is pending (`human_handoff/banglish_and_gold_review_todo.csv`).
- **Evaluation Labels:** Zero real double-annotated human labels exist yet (`H1 HUMAN-REQUIRED`); all baseline quantitative scores carry `labeler_type="rule"`.
