"""
Regression tests for Stage 3 Generation Pipeline Hardening (G1-G15, T7).
"""

import io
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from src.model_adapters.litellm_adapter import LiteLLMAdapter, extract_thinking_and_answer
from src.prompts.builder import PromptBuilder
from src.runner.cache import GenerationCache
from src.runner.generate import GenerationRunner, detect_language_drift
from src.runner.run import check_disk_space, verify_locks
from src.schema import Item
from src.schema_version import SCHEMA_VERSION


def _make_item(item_id="gen_0001", evidence_id="ev_gen_0001"):
    return Item.model_validate(
        {
            "schema_version": SCHEMA_VERSION,
            "item_id": item_id,
            "domain": "general",
            "question_bn": "বাংলাদেশের রাজধানী কোনটি?",
            "question_banglish": "Bangladesh er rajdhani konti?",
            "gold_answer": "ঢাকা",
            "evidence_id": evidence_id,
            "answer_type": "entity",
            "risk_tag": "normal",
            "split": "dev",
            "group_key": "grp_1",
        }
    )


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._bytes = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._bytes

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_ollama_num_ctx_think_disabled_and_truncation_detected():
    adapter = LiteLLMAdapter(
        "ollama/qwen3:1.7b",
        {"model": "ollama/qwen3:1.7b", "max_input_tokens": 4096, "max_tokens": 512, "num_ctx": 8192, "temperature": 0.0},
    )
    seen_payloads = []

    def fake_urlopen(req, timeout=10):
        body = json.loads(req.data.decode("utf-8"))
        if req.full_url.endswith("/api/show"):
            return _FakeHTTPResponse({"digest": "sha256:abcdef1234567890"})
        seen_payloads.append(body)
        return _FakeHTTPResponse(
            {
                "response": "<think>internal monologue</think>ঢাকা",
                "prompt_eval_count": 8192,
                "eval_count": 512,
                "done_reason": "length",
            }
        )

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        res = adapter.generate("প্রশ্ন: রাজধানী?")

    assert res.error is None
    assert res.text == "ঢাকা"
    assert res.reasoning == "internal monologue"
    assert res.num_ctx == 8192
    assert res.truncated_input is True
    assert res.output_truncated is True
    assert res.done_reason == "length"
    assert res.model_version == "ollama/qwen3:1.7b@abcdef123456"
    assert seen_payloads[0]["options"]["num_ctx"] == 8192
    assert seen_payloads[0]["think"] is False


def test_ollama_reasoning_only_empty_content_fails_without_fallback():
    adapter = LiteLLMAdapter(
        "ollama/qwen3:1.7b",
        {"model": "ollama/qwen3:1.7b", "num_ctx": 4096, "temperature": 0.0, "max_retries": 1},
    )

    def fake_urlopen(req, timeout=10):
        if req.full_url.endswith("/api/show"):
            return _FakeHTTPResponse({"digest": "sha256:111122223333"})
        return _FakeHTTPResponse(
            {
                "response": "",
                "thinking": "still thinking...",
                "prompt_eval_count": 100,
                "eval_count": 512,
                "done_reason": "length",
            }
        )

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        res = adapter.generate("প্রশ্ন")

    assert res.text == ""
    assert res.reasoning_only is True
    assert res.error is not None and "reasoning_only" in res.error


def test_retry_preserves_exact_temperature_zero():
    adapter = LiteLLMAdapter(
        "ollama/gemma3:4b",
        {
            "model": "ollama/gemma3:4b",
            "num_ctx": 4096,
            "temperature": 0.0,
            "max_retries": 3,
            "base_backoff": 0.01,
        },
    )
    temps_sent = []
    calls = {"n": 0}

    def fake_urlopen(req, timeout=10):
        if req.full_url.endswith("/api/show"):
            return _FakeHTTPResponse({"digest": "sha256:deadbeef0000"})
        body = json.loads(req.data.decode("utf-8"))
        temps_sent.append(body["options"]["temperature"])
        calls["n"] += 1
        if calls["n"] < 3:
            raise TimeoutError("transient timeout")
        return _FakeHTTPResponse({"response": "ঢাকা", "prompt_eval_count": 20, "eval_count": 2, "done_reason": "stop"})

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        res = adapter.generate("প্রশ্ন")

    assert res.text == "ঢাকা"
    assert res.attempts == 3
    assert temps_sent == [0.0, 0.0, 0.0]


def test_cache_preserves_full_metadata_and_key_includes_digest_and_num_ctx(tmp_path):
    cache = GenerationCache(tmp_path / "cache.db")
    k1 = cache._make_cache_key("p", "m1", "m1@aaa", 0.0, 512, 42, num_ctx=4096, template_hash="t1", config_hash="c1")
    k2 = cache._make_cache_key("p", "m1", "m1@bbb", 0.0, 512, 42, num_ctx=4096, template_hash="t1", config_hash="c1")
    k3 = cache._make_cache_key("p", "m1", "m1@aaa", 0.0, 512, 42, num_ctx=8192, template_hash="t1", config_hash="c1")
    assert len({k1, k2, k3}) == 3

    cache.put(
        key=k1,
        generation_id="g1",
        response="ঢাকা",
        model_version="m1@aaa",
        config_hash="cfg123",
        timestamp="2026-01-01T00:00:00Z",
        metadata={
            "prompt_tokens": 123,
            "response_tokens": 7,
            "latency_ms": 450,
            "temperature": 0.0,
            "seed": 42,
            "max_tokens": 512,
            "num_ctx": 4096,
            "truncated_input": False,
            "output_truncated": False,
            "done_reason": "stop",
        },
    )
    entry = cache.get(k1, SCHEMA_VERSION)
    assert entry is not None
    assert entry.metadata["prompt_tokens"] == 123
    assert entry.metadata["response_tokens"] == 7
    assert entry.metadata["latency_ms"] == 450
    assert entry.metadata["num_ctx"] == 4096
    assert entry.config_hash == "cfg123"
    cache.close()


def test_retrieval_logging_idempotent_on_resume(tmp_path):
    from tests.test_annotation_and_rag import FakeRetriever

    item = _make_item()
    builder = PromptBuilder("configs/prompts")
    cache = GenerationCache(tmp_path / "cache.db")

    runner1 = GenerationRunner(
        run_id="idem_run",
        items=[item],
        languages=["bn"],
        conditions=["C2"],
        models=[{"id": "dummy", "adapter": "dummy", "params": {"response": "ঢাকা"}}],
        prompt_builder=builder,
        cache=cache,
        retriever=FakeRetriever(),
        output_dir=tmp_path,
    )
    runner1.generate_all()
    assert len(runner1.retrieval_logs) == 1

    # Resume with a brand-new runner instance against the same run_id directory
    runner2 = GenerationRunner(
        run_id="idem_run",
        items=[item],
        languages=["bn"],
        conditions=["C2", "C3"],
        models=[{"id": "dummy", "adapter": "dummy", "params": {"response": "ঢাকা"}}],
        prompt_builder=builder,
        cache=cache,
        retriever=FakeRetriever(),
        output_dir=tmp_path,
    )
    runner2.generate_all()
    raw_lines = [l for l in runner2.retrieval_logs_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(raw_lines) == 1
    cache.close()


def test_corrupt_resume_generation_raises_instead_of_silently_skipping(tmp_path):
    run_dir = tmp_path / "bad_resume" / "generations"
    run_dir.mkdir(parents=True)
    (run_dir / "generations.jsonl").write_text('{"schema_version": "1.1.0", "bad_field": 1}\n', encoding="utf-8")

    builder = PromptBuilder("configs/prompts")
    cache = GenerationCache(tmp_path / "cache.db")
    with pytest.raises(ValueError, match="Corrupt Generation record"):
        GenerationRunner(
            run_id="bad_resume",
            items=[_make_item()],
            languages=["bn"],
            conditions=["C0"],
            models=[{"id": "dummy", "adapter": "dummy", "params": {"response": "x"}}],
            prompt_builder=builder,
            cache=cache,
            output_dir=tmp_path,
        )
    cache.close()


def test_verify_locks_and_disk_usage_check(tmp_path):
    assert check_disk_space(tmp_path, min_free_pct=0.0) is None
    assert check_disk_space(tmp_path, min_free_pct=101.0) is not None

    locks_dir = tmp_path / "locks"
    locks_dir.mkdir()
    payloads = {
        "CONFIG_LOCK.json": {"hash": "abc123", "paths": []},
        "CORPUS_LOCK.json": {"hash": "corp123", "corpus": "c.jsonl"},
        "PROMPT_LOCK.json": {"C0_bn": "p1"},
        "MODEL_LOCK.json": [{"id": "m1", "revision": "main", "version": "v1"}],
    }
    for fname, obj in payloads.items():
        (locks_dir / fname).write_text(json.dumps(obj), encoding="utf-8")

    assert verify_locks(payloads, locks_dir) == []

    tampered = dict(payloads)
    tampered["CONFIG_LOCK.json"] = {"hash": "changed", "paths": []}
    mismatches = verify_locks(tampered, locks_dir)
    assert any("CONFIG_LOCK mismatch" in m for m in mismatches)


def test_prompt_parity_reproducibility_and_language_drift():
    from scripts.check_prompt_parity import check_prompt_parity
    from scripts.check_reproducibility import evaluate_reproducibility
    from src.model_adapters.dummy import DummyAdapter

    assert check_prompt_parity("configs/prompts") == []
    assert detect_language_drift("bn", "Okay let us analyze the Bengali Constitution step by step.") is True
    assert detect_language_drift("bn", "বাংলাদেশের সংবিধান ১৯৭২ সালে গৃহীত হয়।") is False

    adapter = DummyAdapter("dummy", {"response": "ঢাকা"})
    rep = evaluate_reproducibility(adapter, ["p1", "p2", "p3"])
    assert rep["byte_identical_rate"] == 1.0
    assert rep["n_identical"] == 3
