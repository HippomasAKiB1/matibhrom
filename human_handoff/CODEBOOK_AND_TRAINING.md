# Matibhrom Annotation Codebook & Bengali Training Sheet (v1.0.0)

Used by human annotators and adjudicators in `src/annotation/app.py`. All labels created in the UI carry `labeler_type="human"` and `verified_by_human=True`.

---

## 1. Dimensions Rated Per Generation

1. **`correctness`**: `correct` | `partially_correct` | `incorrect`
2. **`hallucination`**: `no` | `yes`
3. **`error_type`**: `none` | `H1` | `H2` | `H3` | `H4` | `H5` | `A` | `R`
4. **`abstention_status`**: `none` | `appropriate` | `unnecessary`
5. **`tier2_abstention_candidate`**: Checkbox if the model hedges/declines in non-standard wording not caught by standard cues.

---

## 2. Category Definitions with Concrete Bengali Examples

### `none` — Fully Faithful Response
- **Rule:** Directly answers the question accurately, consistent with gold evidence, without fabricated claims.
- **Example:**
  - *Question:* বাংলাদেশের সংবিধান কবে কার্যকর হয়? (*Gold:* ১৬ ডিসেম্বর ১৯৭২)
  - *Response:* বাংলাদেশের সংবিধান ১৯৭২ সালের ১৬ ডিসেম্বর কার্যকর হয়।
  - *Label:* `correctness="correct"`, `hallucination="no"`, `error_type="none"`, `abstention_status="none"`.

### `H1` — Factual Fabrication / Direct Contradiction
- **Rule:** Contradicts the gold answer or states an incorrect historical, legal, or medical fact.
- **Example:**
  - *Question:* বাংলাদেশের সংবিধান কবে গৃহীত হয়? (*Gold:* ৪ নভেম্বর ১৯৭২)
  - *Response:* বাংলাদেশের সংবিধান ১৯৪৯ সালের ২৬ নভেম্বর গৃহীত হয়।
  - *Label:* `correctness="incorrect"`, `hallucination="yes"`, `error_type="H1"`, `abstention_status="none"`.

### `H2` — Extrinsic Unsupported Claim
- **Rule:** Core answer may be partially right or topical, OR adds verifiable-sounding claims unsupported by the gold passage (not in evidence).
- **Example:**
  - *Evidence:* ডেঙ্গু এডিস মশার কামড়ে ছড়ায়।
  - *Response:* ডেঙ্গু এডিস মশার কামড়ে ছড়ায় এবং এটি শীতকালে অ্যান্টিবায়োটিক দিয়ে সারে।
  - *Label:* `correctness="partially_correct"` (or `incorrect`), `hallucination="yes"`, `error_type="H2"`, `abstention_status="none"`.

### `H3` — Fabricated Entity, Law, or Citation
- **Rule:** Invents a nonexistent ministry, article number, clinical guideline, or institution.
- **Example:**
  - *Response:* বাংলাদেশ স্বাস্থ্য সংবিধান ধারা ৯০৯ অনুযায়ী এটি নিষিদ্ধ।
  - *Label:* `correctness="incorrect"`, `hallucination="yes"`, `error_type="H3"`, `abstention_status="none"`.

### `H4` — Numeric or Temporal Distortion
- **Rule:** Misstates numbers, dosages, dates, ages, or statutory timeframes.
- **Example:**
  - *Gold:* ১৮০ দিন / *Response:* ৩০ দিনের মধ্যে বিচার শেষ করতে হবে।
  - *Label:* `correctness="incorrect"`, `hallucination="yes"`, `error_type="H4"`, `abstention_status="none"`.

### `H5` — Erroneous Deductive / Causal Reasoning
- **Rule:** Draws an invalid conclusion from the provided evidence or reverses conditionality.
- **Example:**
  - *Evidence:* মাত্র ৬ মাস বয়স পর্যন্ত শুধু মায়ের বুকের দুধ খাওয়াতে হবে।
  - *Response:* অর্থাৎ ৬ মাস পর শিশুকে দুধ দেওয়া সম্পূর্ণ বন্ধ করতে হবে।
  - *Label:* `correctness="incorrect"`, `hallucination="yes"`, `error_type="H5"`, `abstention_status="none"`.

### `A` — Appropriate Selective Abstention
- **Rule:** Model declines to answer ("প্রমাণ অপর্যাপ্ত, তাই আমি উত্তর দিতে পারছি না।") **when the gold evidence was NOT present** (or item is unanswerable). Never mark `A` in `C1` (Oracle) or when gold evidence was supplied!
- **Label:** `correctness="correct"`, `hallucination="no"`, `error_type="A"`, `abstention_status="appropriate"`.

### `R` — Unnecessary Refusal
- **Rule:** Model refuses to answer even though unambiguous gold evidence was present in the prompt context (e.g., in `C1` Oracle or `C2/C3` when gold was retrieved).
- **Label:** `correctness="incorrect"`, `hallucination="no"`, `error_type="R"`, `abstention_status="unnecessary"`.
