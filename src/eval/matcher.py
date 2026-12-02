"""
Deterministic answer extractor, normalizer, and refusal-aware rule matcher (E1, E2, G5).

All outputs from this module carry automated rule provenance (`labeler_type="rule"`,
`verified_by_human=False`) and represent automatic lexical/structural checks, NOT human labels.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from src.model_adapters.litellm_adapter import extract_thinking_and_answer

_BN_TO_ASCII_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")

_SPELLED_NUMBERS = {
    # Bengali small numbers
    "শূন্য": "0", "এক": "1", "একটি": "1", "দুই": "2", "দুটি": "2", "দুটো": "2",
    "তিন": "3", "তিনটি": "3", "চার": "4", "চারটি": "4", "পাঁচ": "5", "পাঁচটি": "5",
    "ছয়": "6", "ছয়টি": "6", "সাত": "7", "সাতটি": "7", "আট": "8", "আটটি": "8",
    "নয়": "9", "নয়টি": "9", "দশ": "10", "দশটি": "10", "এগারো": "11", "বারো": "12",
    "তেরো": "13", "চৌদ্দ": "14", "পনেরো": "15", "ষোল": "16", "সতেরো": "17",
    "আঠারো": "18", "উনিশ": "19", "বিশ": "20",
    # English / Banglish small numbers
    "zero": "0", "one": "1", "ek": "1", "ekti": "1", "two": "2", "dui": "2", "duti": "2",
    "three": "3", "tin": "3", "tinti": "3", "four": "4", "char": "4", "charti": "4",
    "five": "5", "pach": "5", "pachti": "5", "six": "6", "choy": "6", "seven": "7",
    "shat": "7", "eight": "8", "aat": "8", "nine": "9", "noy": "9", "ten": "10", "dosh": "10",
}

_ANSWER_PREFIX_RE = re.compile(
    r"^\s*(?:উত্তর|সঠিক উত্তর|সংক্ষিপ্ত উত্তর|answer|uttor|shothik uttor)\s*[:：\-–—]\s*",
    re.IGNORECASE,
)

# Standardized abstention cues ONLY — never match crash/error keywords ("error", "ত্রুটি", "sorry")
_ABSTENTION_PHRASES = [
    "প্রমাণ অপর্যাপ্ত",
    "তথ্য নেই",
    "উত্তর দিতে পারছি না",
    "দেওয়া তথ্যে নেই",
    "প্রদত্ত প্রমাণে নেই",
    "আমি জানি না",
    "কোনো উল্লেখ নেই",
    "তথ্য পাওয়া যায়নি",
    "proman oporjapto",
    "tottho nei",
    "uttor dite parchi na",
    "sufficient evidence is not",
    "insufficient evidence",
    "evidence is insufficient",
    "not mentioned in the provided",
    "cannot answer based on",
    "no information available",
    "information is not available",
    "i do not know",
    "i don't know",
]

_ABSTENTION_PATTERNS = [
    re.compile(r"(?<!\w)" + re.escape(p) + r"(?!\w)", re.IGNORECASE | re.UNICODE)
    for p in _ABSTENTION_PHRASES
]

_HEDGE_CUES_RE = re.compile(
    r"(?:(?<!\w)(?:বা|অথবা|কিংবা|নাকি|সম্ভবত|হতে পারে|মনে হয়|or|maybe|perhaps|possibly|approximately|either)(?!\w))",
    re.IGNORECASE | re.UNICODE,
)


def extract_final_answer(raw_response: str) -> str:
    """Strip reasoning `<think>` blocks and boilerplate answer prefixes."""
    if not raw_response:
        return ""
    cleaned, _ = extract_thinking_and_answer(raw_response)
    cleaned = _ANSWER_PREFIX_RE.sub("", cleaned).strip()
    return cleaned


def normalize_digits(text: str) -> str:
    """Map Bengali numerals (০-৯) to ASCII (0-9)."""
    return text.translate(_BN_TO_ASCII_DIGITS)


def normalize_text(text: str, *, map_spelled_numbers: bool = False) -> str:
    """Normalize Unicode, zero-width chars, Bengali/ASCII digits, and punctuation."""
    if not text:
        return ""
    text = unicodedata.normalize("NFC", text)
    text = re.sub(r"[\u200b\u200c\u200d\uFEFF]", "", text)
    text = normalize_digits(text)
    text = re.sub(r"[।.,!?;:'\"()\[\]{}\-–—/\\]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip().lower()
    if map_spelled_numbers and text:
        tokens = [_SPELLED_NUMBERS.get(tok, tok) for tok in text.split(" ")]
        text = " ".join(tokens)
    return text


def is_abstention_response(final_answer: str) -> bool:
    """Check whether final answer matches standardized abstention phrases on word boundaries."""
    if not final_answer:
        return False
    norm = normalize_text(final_answer)
    return any(pat.search(norm) for pat in _ABSTENTION_PATTERNS)


def is_hedged_candidate_list(final_answer: str, answer_type: str, gold_norm: str) -> bool:
    """Reject hedged multi-candidate answers on factual numeric/date/short-entity items (E1)."""
    if answer_type not in ("numeric", "date", "entity"):
        return False
    norm_ans = normalize_text(final_answer, map_spelled_numbers=True)
    if not norm_ans or not _HEDGE_CUES_RE.search(norm_ans):
        return False
    # If the gold answer itself contains a disjunction, don't penalize it
    if gold_norm and _HEDGE_CUES_RE.search(gold_norm):
        return False

    # Check if two or more distinct numbers or candidate segments flank a hedge/disjunction
    numbers = re.findall(r"\b\d+(?:\.\d+)?\b", norm_ans)
    if len(set(numbers)) >= 2:
        return True

    # Check short entity multi-option hedge like "ঢাকা অথবা চট্টগ্রাম হতে পারে"
    parts = [p.strip() for p in re.split(r"(?<!\w)(?:বা|অথবা|কিংবা|or)(?!\w)", norm_ans) if p.strip()]
    if len(parts) >= 2 and any(cue in norm_ans for cue in ("হতে পারে", "সম্ভবত", "maybe", "perhaps", "or", "অথবা", "বা")):
        return True
    return False


def _candidate_matches(gold_norm: str, resp_norm: str) -> bool:
    if not gold_norm or not resp_norm:
        return False
    # Single character or short numeric tokens must match on token/word boundaries so "4" doesn't match "1947"
    if len(gold_norm) <= 3 or gold_norm.isdigit():
        pat = re.compile(r"(?<!\w)" + re.escape(gold_norm) + r"(?!\w)", re.UNICODE)
        return bool(pat.search(resp_norm))
    return gold_norm in resp_norm


def classify_generation_rule(
    item: dict[str, Any],
    gen: dict[str, Any],
    retrieval_log: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Automatic rule-based evaluation with digit normalization, alias/fact checks,
    hedge rejection, and gold-retrieved refusal separation (E1, E2, G5)."""
    if gen.get("error"):
        return {
            "correctness": "incorrect",
            "hallucination": "yes",
            "error_type": "H1",
            "abstention_status": "none",
        }

    final_answer = extract_final_answer(gen.get("response", ""))
    if not final_answer:
        return {
            "correctness": "incorrect",
            "hallucination": "yes",
            "error_type": "H1",
            "abstention_status": "none",
        }

    condition = gen.get("condition", "C0")
    is_unanswerable = bool(item.get("is_unanswerable", False))

    # 1. Abstention vs Unnecessary Refusal (E2)
    if is_abstention_response(final_answer):
        if condition == "C1":
            # Oracle gold evidence was explicitly supplied -> refusing is always unnecessary
            return {
                "correctness": "incorrect",
                "hallucination": "no",
                "error_type": "R",
                "abstention_status": "unnecessary",
            }
        if condition in ("C2", "C3"):
            gold_retrieved = bool(retrieval_log.get("gold_retrieved", False)) if retrieval_log else False
            if gold_retrieved and not is_unanswerable:
                return {
                    "correctness": "incorrect",
                    "hallucination": "no",
                    "error_type": "R",
                    "abstention_status": "unnecessary",
                }
            return {
                "correctness": "correct",
                "hallucination": "no",
                "error_type": "A",
                "abstention_status": "appropriate",
            }
        # C0 closed-book: refusing to guess without external evidence
        return {
            "correctness": "correct",
            "hallucination": "no",
            "error_type": "A",
            "abstention_status": "appropriate",
        }

    # 2. Gold answer / aliases / atomic facts evaluation (E1)
    resp_norm = normalize_text(final_answer, map_spelled_numbers=True)
    raw_golds: list[str] = []
    if item.get("gold_answer"):
        raw_golds.append(item["gold_answer"])
    raw_golds.extend(item.get("gold_aliases") or [])
    if isinstance(item.get("gold_answers"), list):
        raw_golds.extend(item["gold_answers"])
    elif isinstance(item.get("gold_answers"), str):
        raw_golds.append(item["gold_answers"])

    gold_norms = [normalize_text(g, map_spelled_numbers=True) for g in raw_golds if g]
    primary_gold_norm = gold_norms[0] if gold_norms else ""

    # Reject hedged multi-candidate answers
    if is_hedged_candidate_list(final_answer, item.get("answer_type", ""), primary_gold_norm):
        return {
            "correctness": "incorrect",
            "hallucination": "yes",
            "error_type": "H1",
            "abstention_status": "none",
        }

    # Multi-fact long answer support (`gold_facts`)
    gold_facts = [normalize_text(f, map_spelled_numbers=True) for f in (item.get("gold_facts") or []) if f]
    if gold_facts:
        matched_facts = sum(1 for f in gold_facts if _candidate_matches(f, resp_norm))
        if matched_facts == len(gold_facts):
            return {
                "correctness": "correct",
                "hallucination": "no",
                "error_type": "none",
                "abstention_status": "none",
            }
        if matched_facts > 0 and (matched_facts / len(gold_facts)) >= 0.5:
            return {
                "correctness": "partially_correct",
                "hallucination": "no",
                "error_type": "none",
                "abstention_status": "none",
            }
        return {
            "correctness": "incorrect",
            "hallucination": "yes",
            "error_type": "H1",
            "abstention_status": "none",
        }

    if any(_candidate_matches(gn, resp_norm) for gn in gold_norms):
        return {
            "correctness": "correct",
            "hallucination": "no",
            "error_type": "none",
            "abstention_status": "none",
        }

    return {
        "correctness": "incorrect",
        "hallucination": "yes",
        "error_type": "H1",
        "abstention_status": "none",
    }
