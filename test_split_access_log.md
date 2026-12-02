# Held-Out Test Split Access Log

Every execution against the frozen `test` split must be recorded here with run ID, date, models, lock hash verification status, and scientific purpose (G11).

| Date (UTC) | Run ID | Models | Purpose | Status / Notes |
| :--- | :--- | :--- | :--- | :--- |
| 2026-10-xx | `test_qwen1.7b_v1` | `ollama/qwen3:1.7b` | Historical baseline test run prior to Stage 3/5 remediation | Legacy baseline; ran with `num_ctx=2048` and Qwen think mode enabled; superseded after Phases 1–4. |
| 2026-10-xx | `test_gemma4b_stratified30_v1` | `ollama/gemma3:4b` | Historical partial test run (90 stratified items, $N=720$) | Legacy partial slice; unequal item set vs Qwen; superseded after Phases 1–4. |
