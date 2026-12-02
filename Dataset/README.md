# Legal Dataset Provenance Note (`B7`)

- `legal_items.csv` contains 229 curated statutory legal QA pairs: 200 items with Bengali evidence (`evidence_language == "bn"`) and 29 items with English statutory evidence (`evidence_language == "en"`).
- `legal_items_en.csv` is an exact extracted copy of those 29 English-evidence rows from `legal_items.csv`. It is preserved here for traceability only and is excluded from benchmark compilation so no duplicate items enter `data/benchmark/items.jsonl`.
- Those 29 English-evidence items are preserved in `data/benchmark/reserve_items.jsonl` (`drop_reason: "non_bengali_evidence"`) pending human Bengali translation & review.
