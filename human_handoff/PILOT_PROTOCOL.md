# Matibhrom Human Annotation Pilot & Validation Protocol (`H1`)

## 1. Prerequisites & Token Provisioning
1. Provision distinct, hashed tokens for at least **2 independent native Bengali annotators** and **1 adjudicator**:
   ```bash
   python scripts/make_annotator_token.py --annotator-id human_bn_1 --role annotator
   python scripts/make_annotator_token.py --annotator-id human_bn_2 --role annotator
   python scripts/make_annotator_token.py --annotator-id lead_adjudicator --role adjudicator
   ```
2. Distribute tokens privately (do **not** commit `configs/annotation_tokens.json`).

## 2. Stratified Sample Creation (200–300 Generations, 25% Overlap)
Run after Stage 3/4 pipeline reruns finish on `dev`:
```bash
python scripts/sample_for_annotation.py \
  --run-id <RUN_ID> \
  --items data/benchmark/items.jsonl \
  --config configs/annotation.yaml \
  --stratified-max 240
```
This writes `annotation_plan/primary.jsonl`, `annotation_plan/overlap.jsonl` (25% double-annotated across domain $\times$ condition $\times$ model), and `annotation_plan/pilot.jsonl`.

## 3. Pilot Gate ($\kappa \ge 0.70$, Minimum $N \ge 30$ Overlap)
1. Both annotators sign into the blinded Streamlit portal (`model_id`, `condition`, `domain` hidden):
   ```bash
   streamlit run src/annotation/app.py -- --run-id <RUN_ID> --items data/benchmark/items.jsonl --evidence data/benchmark/evidence.jsonl
   ```
2. Annotate at least $30\text{--}60$ overlap items independently (without discussing individual predictions).
3. Run the IAA gate:
   ```bash
   python scripts/compute_iaa.py --run-id <RUN_ID> --pilot
   ```
   - If Cohen's $\kappa < 0.70$ on `hallucination` or `correctness`, resolve codebook ambiguities together, retrain, and annotate a fresh pilot batch before full annotation.

## 4. Full Pass, Adjudication & Matcher Error Calibration
1. Complete the remaining items in `primary.jsonl` and `overlap.jsonl` ($200\text{--}300$ total generations).
2. Adjudicator logs into `Adjudication Queue` in the Streamlit sidebar to resolve all overlap disagreements and flag severe medical/legal errors (`adjudications.jsonl`).
3. Measure automated rule matcher (`src/eval/matcher.py`) precision, recall, F1, and 95% Wilson CIs against the adjudicated human ground truth, and report those calibration bounds in the paper.
