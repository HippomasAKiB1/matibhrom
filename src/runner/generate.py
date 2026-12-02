"""
Core generation loop for Matibhrom (G1-G11, G15 remediation).
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.hashing import hash_prompt
from src.io_atomic import flush_writer, read_jsonl_clean, write_jsonl_atomic
from src.model_adapters import get_adapter_class
from src.prompts.builder import PromptBuilder
from src.runner.cache import GenerationCache
from src.runner.locks import LockError, clean_stale_locks, create_lock_atomic, release_lock, remove_lock
from src.runner.logging_utils import get_logger
from src.schema import Generation, Item, RetrievalLog

logger = get_logger(__name__)

_BN_CHAR_RE = re.compile(r"[\u0980-\u09FF]")
_LATIN_CHAR_RE = re.compile(r"[A-Za-z]")


def detect_language_drift(language: str, text: str) -> bool:
    """Flag True when a Standard Bangla (`bn`) prompt yields mostly non-Bangla letters."""
    if language != "bn" or not text:
        return False
    bn_count = len(_BN_CHAR_RE.findall(text))
    latin_count = len(_LATIN_CHAR_RE.findall(text))
    total = bn_count + latin_count
    if total < 20:
        return False
    return (bn_count / total) < 0.25


class GenerationRunner:
    """Core runner that orchestrates generation across all conditions."""

    def __init__(
        self,
        run_id: str,
        items: list[Item],
        languages: list[str],
        conditions: list[str],
        models: list[dict],
        prompt_builder: PromptBuilder,
        cache: GenerationCache,
        retriever: Any | None = None,
        output_dir: str | Path = "outputs",
        workers: int = 1,
        raise_on_failure: bool = True,
        use_cache: bool = True,
        config_hash: str = "",
    ):
        self.run_id = run_id
        self.items = items
        self.languages = languages
        self.conditions = conditions
        self.models = models
        self.prompt_builder = prompt_builder
        self.cache = cache
        self.retriever = retriever
        self.output_dir = Path(output_dir)
        self.workers = max(1, workers)
        self.raise_on_failure = raise_on_failure
        self.use_cache = use_cache
        self.config_hash = config_hash

        self.generated_count = 0
        self.cache_hits = 0
        self.failed_count = 0
        self.warning_count = 0
        self.retrieval_logs: list[RetrievalLog] = []

        self._retrieval_lock = threading.Lock()
        self._generations_lock = threading.Lock()
        self._adapter_lock = threading.Lock()
        self._adapters: dict[str, Any] = {}
        self._global_retrieval_cache: dict[tuple[str, str], tuple[list[dict], str]] = {}
        self._logged_retrieval_keys: set[tuple[str, str]] = set()
        self._template_hashes = self.prompt_builder.get_template_hashes()

        self.generations_dir = self.output_dir / run_id / "generations"
        self.generations_dir.mkdir(parents=True, exist_ok=True)

        self.retrieval_dir = self.output_dir / run_id / "retrieval"
        self.retrieval_dir.mkdir(parents=True, exist_ok=True)
        self.retrieval_logs_path = self.retrieval_dir / "retrieval_logs.jsonl"

        self.locks_dir = self.output_dir / run_id / "locks"
        self.locks_dir.mkdir(parents=True, exist_ok=True)

        self.generations_path = self.generations_dir / "generations.jsonl"
        self.failures_path = self.output_dir / run_id / "failures.jsonl"
        self.corrupt_log_path = self.output_dir / run_id / "corrupt_lines.log"

        clean_stale_locks(self.locks_dir)

        # Resumability: load and strictly validate existing generations (G10: never swallow corrupt records)
        self.existing_generations: dict[str, Generation] = {}
        if self.generations_path.exists():
            records = read_jsonl_clean(self.generations_path, self.corrupt_log_path)
            for idx, r in enumerate(records, 1):
                try:
                    g = Generation.model_validate(r)
                    self.existing_generations[g.generation_id] = g
                except Exception as exc:
                    msg = f"Corrupt Generation record #{idx} in {self.generations_path}: {exc}"
                    logger.error(msg)
                    raise ValueError(msg) from exc

        # G8: Load existing retrieval logs so resumed runs remain strictly idempotent
        if self.retrieval_logs_path.exists():
            ret_records = read_jsonl_clean(self.retrieval_logs_path, self.corrupt_log_path)
            for idx, rr in enumerate(ret_records, 1):
                try:
                    log = RetrievalLog.model_validate(rr)
                except Exception as exc:
                    msg = f"Corrupt RetrievalLog record #{idx} in {self.retrieval_logs_path}: {exc}"
                    logger.error(msg)
                    raise ValueError(msg) from exc
                key = (log.item_id, log.language)
                self._logged_retrieval_keys.add(key)
                self.retrieval_logs.append(log)
                retrieved_dicts = [p.model_dump() for p in log.retrieved]
                if self.retriever is not None:
                    ctx = self.retriever.build_context(retrieved_dicts)
                else:
                    ctx = "\n".join(f"[Passage {p['rank']}] {p['text']}" for p in retrieved_dicts)
                self._global_retrieval_cache[key] = (retrieved_dicts, ctx)

    def _generate_generation_id(self, item_id: str, language: str, condition: str, model_id: str) -> str:
        payload = f"{self.run_id}|{item_id}|{language}|{condition}|{model_id}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def _get_adapter(self, model_config: dict) -> Any:
        """Reuse one adapter instance per model_id across the run (G9)."""
        model_id = model_config["id"]
        with self._adapter_lock:
            if model_id not in self._adapters:
                adapter_name = model_config["adapter"]
                adapter_cls = get_adapter_class(adapter_name)
                params = dict(model_config.get("params", {}))
                if "max_input_tokens" in model_config and "max_input_tokens" not in params:
                    params["max_input_tokens"] = model_config["max_input_tokens"]
                self._adapters[model_id] = adapter_cls(model_id=model_id, params=params)
            return self._adapters[model_id]

    def _get_model_version(self, model_config: dict, adapter: Any) -> str:
        """Resolve real model digest/version instead of fabricating `<adapter>-1.0` (G6)."""
        if hasattr(adapter, "resolve_model_version"):
            return str(adapter.resolve_model_version())
        if hasattr(adapter, "version"):
            return str(adapter.version)
        rev = model_config.get("revision")
        if rev:
            return f"{model_config['id']}@{rev}"
        return f"{model_config['adapter']}:{model_config['id']}"

    def _get_retrieval_for(self, item: Item, language: str, question: str) -> tuple[list[dict], str]:
        """Idempotent once-per-(item, language) retrieval reused byte-identically across C2 and C3 (G8)."""
        cache_key = (item.item_id, language)
        with self._retrieval_lock:
            if cache_key in self._global_retrieval_cache:
                return self._global_retrieval_cache[cache_key]

            retrieved, gold_retrieved, recall_at_k = self.retriever.retrieve_for_item(
                item_id=item.item_id, question=question, evidence_id=item.evidence_id
            )
            context = self.retriever.build_context(retrieved)
            self._global_retrieval_cache[cache_key] = (retrieved, context)

            if cache_key not in self._logged_retrieval_keys:
                log = RetrievalLog(
                    run_id=self.run_id,
                    item_id=item.item_id,
                    language=language,
                    query=question,
                    query_hash=hash_prompt(question),
                    top_k=self.retriever.top_k,
                    retrieved=[
                        {
                            "rank": p["rank"],
                            "passage_id": p["passage_id"],
                            "evidence_id": p["evidence_id"],
                            "score": p["score"],
                            "text": p["text"],
                        }
                        for p in retrieved
                    ],
                    gold_evidence_id=item.evidence_id,
                    gold_retrieved=gold_retrieved,
                    recall_at_k=recall_at_k,
                    index_version=getattr(self.retriever, "index_version", ""),
                    corpus_version=getattr(self.retriever, "corpus_version", ""),
                )
                self.retrieval_logs.append(log)
                self._logged_retrieval_keys.add(cache_key)
                write_jsonl_atomic(str(self.retrieval_logs_path), log.model_dump())

            return retrieved, context

    def _process_task(self, task: tuple[Item, str, str, dict]) -> Generation | None:
        item, language, condition, model_config = task
        model_id = model_config["id"]
        params = model_config.get("params", {})
        question = item.question_bn if language == "bn" else item.question_banglish

        # Build prompt + evidence_ids_used (§9.10)
        truncated_input = False
        if condition == "C0":
            evidence_ids_used: list[str] = []
            prompt, template_name = self.prompt_builder.build_prompt(
                item=item, language=language, condition=condition
            )
        elif condition == "C1":
            evidence = self._get_evidence(item)
            evidence_ids_used = [item.evidence_id]
            max_input_tokens = model_config.get("max_input_tokens")
            if max_input_tokens and self.retriever is not None:
                max_ev_tokens = max(50, max_input_tokens - params.get("max_tokens", 512) - 300)
                ev_chunks = self.retriever.get_evidence_chunks(item.evidence_id)
                truncated_ev = self.retriever.build_context(ev_chunks, max_tokens=max_ev_tokens)
                if len(truncated_ev) < len(evidence):
                    evidence = truncated_ev
                    truncated_input = True
            prompt, template_name = self.prompt_builder.build_prompt(
                item=item, language=language, condition=condition, evidence=evidence
            )
        elif condition in ("C2", "C3"):
            if self.retriever is None:
                logger.warning(f"No retriever for {condition}, skipping")
                return None
            retrieved, retrieved_context = self._get_retrieval_for(item, language, question)
            seen: set[str] = set()
            evidence_ids_used = []
            for p in retrieved:
                if p["evidence_id"] not in seen:
                    seen.add(p["evidence_id"])
                    evidence_ids_used.append(p["evidence_id"])
            max_input_tokens = model_config.get("max_input_tokens")
            if max_input_tokens:
                max_ctx_tokens = max(50, max_input_tokens - params.get("max_tokens", 512) - 300)
                truncated_ctx = self.retriever.build_context(retrieved, max_tokens=max_ctx_tokens)
                if len(truncated_ctx) < len(retrieved_context):
                    retrieved_context = truncated_ctx
                    truncated_input = True
            prompt, template_name = self.prompt_builder.build_prompt(
                item=item, language=language, condition=condition, retrieved_context=retrieved_context
            )
        else:
            raise ValueError(f"Unknown condition: {condition}")

        generation_id = self._generate_generation_id(item.item_id, language, condition, model_id)

        with self._generations_lock:
            if generation_id in self.existing_generations:
                logger.info(f"Generation {generation_id} already in generations.jsonl, skipping")
                return self.existing_generations[generation_id]

        adapter = self._get_adapter(model_config)
        model_version = self._get_model_version(model_config, adapter)
        num_ctx = params.get("num_ctx") or model_config.get("max_input_tokens")
        template_hash = self._template_hashes.get(f"{template_name}.txt", "")
        temperature = float(params.get("temperature", 0.0))
        max_tokens = int(params.get("max_tokens", 512))
        seed = params.get("seed", 42)

        cache_key = self.cache._make_cache_key(
            prompt=prompt,
            model_id=model_id,
            model_version=model_version,
            temperature=temperature,
            max_tokens=max_tokens,
            seed=seed,
            num_ctx=num_ctx,
            template_hash=template_hash,
            config_hash=self.config_hash,
        )

        if self.use_cache:
            cached = self.cache.get(cache_key, self.cache.SCHEMA_VERSION)
            if cached and cached.response:
                logger.info(f"Cache hit for {cache_key[:8]}...")
                gen = self._create_generation_from_cache(
                    cached,
                    item,
                    language,
                    condition,
                    model_id,
                    model_version,
                    prompt=prompt,
                    evidence_ids_used=evidence_ids_used,
                    truncated_input=truncated_input,
                    generation_id=generation_id,
                    default_temperature=temperature,
                    default_max_tokens=max_tokens,
                    default_seed=seed,
                    default_num_ctx=num_ctx,
                )
                with self._generations_lock:
                    self.cache_hits += 1
                    write_jsonl_atomic(str(self.generations_path), gen.model_dump())
                    flush_writer(self.generations_path)
                    self.existing_generations[generation_id] = gen
                return gen

        lock_path = self.locks_dir / f"{generation_id}.lock"
        try:
            lock_fd = create_lock_atomic(lock_path)
        except LockError:
            logger.info(f"Generation {generation_id} already claimed, skipping")
            return None

        try:
            result = adapter.generate(prompt)

            if result.error or not result.text:
                err_msg = result.error or "Empty completion from model"
                logger.warning(f"Generation failure on item {item.item_id}, model {model_id}: {err_msg}")
                resolved_model_version = result.model_version or model_version
                timestamp = datetime.now(timezone.utc).isoformat()
                failure_record = {
                    "run_id": self.run_id,
                    "generation_id": generation_id,
                    "item_id": item.item_id,
                    "language": language,
                    "condition": condition,
                    "model_id": model_id,
                    "model_version": resolved_model_version,
                    "prompt_hash": hash_prompt(prompt),
                    "error": err_msg,
                    "reasoning_only": bool(getattr(result, "reasoning_only", False)),
                    "attempts": int(getattr(result, "attempts", 1)),
                    "timestamp": timestamp,
                }
                with self._generations_lock:
                    write_jsonl_atomic(str(self.failures_path), failure_record)
                    flush_writer(self.failures_path)
                    self.failed_count += 1
                if self.raise_on_failure:
                    raise RuntimeError(
                        f"Generation failure on item {item.item_id}, model {model_id}: {err_msg}"
                    )
                return None

            resolved_model_version = result.model_version or model_version
            timestamp = datetime.now(timezone.utc).isoformat()
            final_trunc_input = truncated_input or bool(getattr(result, "truncated_input", False))
            final_num_ctx = getattr(result, "num_ctx", None) or num_ctx
            final_done_reason = getattr(result, "done_reason", None)
            final_out_trunc = bool(getattr(result, "output_truncated", False))
            final_reasoning = getattr(result, "reasoning", "") or ""
            final_reasoning_only = bool(getattr(result, "reasoning_only", False))
            final_attempts = int(getattr(result, "attempts", 1))
            drift = detect_language_drift(language, result.text)

            generation = Generation(
                run_id=self.run_id,
                generation_id=generation_id,
                item_id=item.item_id,
                language=language,
                condition=condition,
                model_id=model_id,
                model_version=resolved_model_version,
                prompt=prompt,
                prompt_hash=hash_prompt(prompt),
                prompt_tokens=result.prompt_tokens,
                response=result.text,
                response_tokens=result.response_tokens,
                evidence_ids_used=evidence_ids_used,
                temperature=temperature,
                seed=seed,
                max_tokens=max_tokens,
                timestamp=timestamp,
                latency_ms=result.latency_ms,
                cost_usd=result.cost_usd,
                truncated_input=final_trunc_input,
                output_truncated=final_out_trunc,
                num_ctx=final_num_ctx,
                done_reason=final_done_reason,
                reasoning=final_reasoning,
                reasoning_only=final_reasoning_only,
                language_drift=drift,
                config_hash=self.config_hash,
                attempts=final_attempts,
                error=result.error,
            )

            cache_meta = {
                "prompt_tokens": result.prompt_tokens,
                "response_tokens": result.response_tokens,
                "latency_ms": result.latency_ms,
                "cost_usd": result.cost_usd,
                "temperature": temperature,
                "seed": seed,
                "max_tokens": max_tokens,
                "num_ctx": final_num_ctx,
                "truncated_input": final_trunc_input,
                "output_truncated": final_out_trunc,
                "done_reason": final_done_reason,
                "reasoning": final_reasoning,
                "reasoning_only": final_reasoning_only,
                "language_drift": drift,
                "attempts": final_attempts,
                "template_hash": template_hash,
            }

            self.cache.put(
                key=cache_key,
                generation_id=generation_id,
                response=result.text,
                model_version=resolved_model_version,
                config_hash=self.config_hash,
                timestamp=timestamp,
                metadata=cache_meta,
            )

            with self._generations_lock:
                write_jsonl_atomic(str(self.generations_path), generation.model_dump())
                flush_writer(self.generations_path)
                self.existing_generations[generation_id] = generation
                self.generated_count += 1

            return generation
        finally:
            release_lock(lock_fd)
            remove_lock(lock_path)

    def generate_all(self) -> list[Generation]:
        """Run generation across all items, languages, conditions, and models."""
        tasks = [
            (item, language, condition, model_config)
            for item in self.items
            for language in self.languages
            for condition in self.conditions
            for model_config in self.models
        ]

        generations: list[Generation] = []
        total_tasks = len(tasks)
        try:
            if self.workers > 1:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=self.workers) as executor:
                    results = list(executor.map(self._process_task, tasks))
                    generations = [g for g in results if g is not None]
            else:
                for idx, task in enumerate(tasks):
                    g = self._process_task(task)
                    if g is not None:
                        generations.append(g)
                    if (idx + 1) % 10 == 0 or (idx + 1) == total_tasks:
                        logger.info(
                            f"Progress: [{idx + 1}/{total_tasks}] ({(idx + 1) / max(1, total_tasks) * 100:.1f}%) completed"
                        )
        finally:
            # G9/G10: Unload each cached adapter instance once and log failures rather than swallowing
            with self._adapter_lock:
                adapters_to_unload = list(self._adapters.items())
            for model_id, adapter in adapters_to_unload:
                try:
                    adapter.unload()
                except Exception as exc:
                    self.warning_count += 1
                    logger.warning(f"Failed to unload adapter for {model_id}: {exc}")

        return generations

    def _get_evidence(self, item: Item) -> str:
        """Get chunk-matched evidence for C1 (§8.10)."""
        if self.retriever is None:
            return ""
        evidence_chunks = self.retriever.get_evidence_chunks(item.evidence_id)
        return self.retriever.build_context(evidence_chunks)

    def _create_generation_from_cache(
        self,
        cached,
        item,
        language,
        condition,
        model_id,
        model_version,
        prompt: str = "",
        evidence_ids_used: list[str] | None = None,
        truncated_input: bool = False,
        generation_id: str = "",
        default_temperature: float = 0.0,
        default_max_tokens: int = 512,
        default_seed: int | None = 42,
        default_num_ctx: int | None = None,
    ) -> Generation:
        """Create a Generation object restoring exact cached metadata (G6)."""
        meta = getattr(cached, "metadata", None) or {}
        resp = cached.response
        return Generation(
            run_id=self.run_id,
            generation_id=generation_id or cached.generation_id,
            item_id=item.item_id,
            language=language,
            condition=condition,
            model_id=model_id,
            model_version=cached.model_version or model_version,
            prompt=prompt,
            prompt_hash=hash_prompt(prompt) if prompt else "",
            prompt_tokens=int(meta["prompt_tokens"]) if "prompt_tokens" in meta else (len(prompt.split()) if prompt else 0),
            response=resp,
            response_tokens=int(meta["response_tokens"]) if "response_tokens" in meta else len(resp.split()),
            evidence_ids_used=evidence_ids_used or [],
            temperature=float(meta.get("temperature", default_temperature)),
            seed=meta.get("seed", default_seed),
            max_tokens=int(meta.get("max_tokens", default_max_tokens)),
            timestamp=cached.timestamp,
            latency_ms=meta.get("latency_ms"),
            cost_usd=meta.get("cost_usd"),
            truncated_input=bool(meta.get("truncated_input", False)) or truncated_input,
            output_truncated=bool(meta.get("output_truncated", False)),
            num_ctx=meta.get("num_ctx", default_num_ctx),
            done_reason=meta.get("done_reason"),
            reasoning=meta.get("reasoning", ""),
            reasoning_only=bool(meta.get("reasoning_only", False)),
            language_drift=bool(meta.get("language_drift", detect_language_drift(language, resp))),
            config_hash=cached.config_hash or self.config_hash,
            attempts=int(meta.get("attempts", 1)),
        )
