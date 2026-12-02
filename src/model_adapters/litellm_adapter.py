"""
LiteLLM and local Ollama model adapter for Matibhrom (G1-G4, G6, T7 remediation).

- Lazy dotenv and litellm imports (zero import-time side effects).
- Explicit `num_ctx` propagated from config (never hardcoded to 2048).
- Disables Ollama `think` mode when configured (`think: false` for Qwen3) and
  separates any `<think>...</think>` blocks from final `text`.
- Never mutates `temperature` on retries (preserves strict determinism).
- Never falls back to `reasoning_content` as the final answer.
- Resolves real model digest via Ollama `/api/show`.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.request
from typing import Any

from .base import GenerationResult, ModelAdapter

logger = logging.getLogger(__name__)

_ENV_LOADED = False
_THINK_BLOCK_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL | re.IGNORECASE)


def _ensure_env_loaded() -> None:
    global _ENV_LOADED
    if not _ENV_LOADED:
        try:
            from dotenv import load_dotenv
            load_dotenv()
        except ImportError:
            pass
        _ENV_LOADED = True


def _get_litellm():
    _ensure_env_loaded()
    import litellm
    return litellm


def extract_thinking_and_answer(raw_text: str) -> tuple[str, str]:
    """Separate `<think>...</think>` reasoning blocks from final answer text."""
    if not raw_text:
        return "", ""
    thoughts = _THINK_BLOCK_RE.findall(raw_text)
    cleaned = _THINK_BLOCK_RE.sub("", raw_text).strip()
    # Handle unclosed <think> if response truncated mid-reasoning
    if "<think>" in cleaned.lower():
        idx = cleaned.lower().find("<think>")
        thoughts.append(cleaned[idx + len("<think>"):].strip())
        cleaned = cleaned[:idx].strip()
    return cleaned, "\n".join(t.strip() for t in thoughts if t.strip())


class LiteLLMAdapter(ModelAdapter):
    def __init__(self, model_id: str, params: dict):
        super().__init__(model_id, params)
        self.model = params.get("model", model_id)
        self.temperature = params.get("temperature", 0.0)
        self.max_tokens = int(params.get("max_tokens", 512))
        self.seed = params.get("seed", 42)
        self.top_p = params.get("top_p", 1.0)
        self.api_base = params.get("api_base")
        self.is_ollama = self.model.startswith("ollama/")

        max_input_tokens = int(params.get("max_input_tokens", 4096))
        default_ctx = max(4096, max_input_tokens + self.max_tokens)
        self.num_ctx = int(params.get("num_ctx", default_ctx))

        # Disable thinking mode by default on Ollama reasoning models unless explicitly requested
        self.think: bool | None = params.get("think")
        if self.think is None and self.is_ollama and "qwen3" in self.model.lower():
            self.think = False

        # Retry configuration
        self.max_retries = int(params.get("max_retries", 3))
        self.base_backoff = float(params.get("base_backoff", 2.0))
        self._resolved_digest: str | None = None

    def resolve_model_version(self) -> str:
        """Query Ollama `/api/show` for real model digest; cache result."""
        if not self.is_ollama:
            return self.model
        if self._resolved_digest is not None:
            return self._resolved_digest

        clean_model = self.model.replace("ollama/", "", 1)
        api_base = self.api_base or os.environ.get("OLLAMA_API_BASE", "http://localhost:11434")
        try:
            payload = json.dumps({"name": clean_model}).encode("utf-8")
            req = urllib.request.Request(
                f"{api_base}/api/show",
                data=payload,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                info = json.loads(resp.read().decode("utf-8"))
            digest = ""
            if isinstance(info, dict):
                digest = str(info.get("digest") or "")
                if not digest and isinstance(info.get("details"), dict):
                    digest = str(info["details"].get("digest") or "")
            if digest:
                short_digest = digest.replace("sha256:", "")[:12]
                self._resolved_digest = f"ollama/{clean_model}@{short_digest}"
                return self._resolved_digest
        except Exception as exc:
            logger.debug(f"Could not resolve Ollama digest via /api/show for {clean_model}: {exc}")

        self._resolved_digest = f"ollama/{clean_model}"
        return self._resolved_digest

    def _generate_ollama(self, prompt: str) -> GenerationResult:
        clean_model = self.model.replace("ollama/", "", 1)
        api_base = self.api_base or os.environ.get("OLLAMA_API_BASE", "http://localhost:11434")
        resolved_version = self.resolve_model_version()
        last_error: Exception | None = None

        for attempt in range(self.max_retries):
            attempts = attempt + 1
            try:
                start_time = time.time()
                body: dict[str, Any] = {
                    "model": clean_model,
                    "prompt": prompt,
                    "stream": False,
                    "options": {
                        "num_ctx": self.num_ctx,
                        "temperature": self.temperature,
                        "num_predict": self.max_tokens,
                        "seed": self.seed if self.seed is not None else 42,
                        "top_p": self.top_p if self.top_p is not None else 1.0,
                    },
                }
                if self.think is not None:
                    body["think"] = bool(self.think)

                payload = json.dumps(body).encode("utf-8")
                req = urllib.request.Request(
                    f"{api_base}/api/generate",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=180) as resp:
                    res = json.loads(resp.read().decode("utf-8"))

                raw_response = res.get("response", "") or ""
                api_thinking = res.get("thinking", "") or ""
                cleaned_text, block_thinking = extract_thinking_and_answer(raw_response)
                combined_thinking = "\n".join(t for t in (api_thinking, block_thinking) if t)

                latency_ms = int((time.time() - start_time) * 1000)
                prompt_tokens = int(res.get("prompt_eval_count", 0) or 0)
                response_tokens = int(res.get("eval_count", 0) or 0)
                done_reason = res.get("done_reason")

                truncated_input = self.num_ctx > 0 and prompt_tokens >= self.num_ctx
                output_truncated = (done_reason == "length") or (
                    self.max_tokens > 0 and response_tokens >= self.max_tokens
                )

                # G4: Do NOT fall back to thinking/reasoning when final answer text is empty
                if not cleaned_text:
                    reasoning_only = bool(combined_thinking)
                    err = (
                        "Empty final content (reasoning_only)"
                        if reasoning_only
                        else "Empty completion from Ollama"
                    )
                    return GenerationResult(
                        text="",
                        model_version=resolved_version,
                        prompt_tokens=prompt_tokens,
                        response_tokens=response_tokens,
                        latency_ms=latency_ms,
                        cost_usd=0.0,
                        error=err,
                        num_ctx=self.num_ctx,
                        truncated_input=truncated_input,
                        done_reason=done_reason,
                        output_truncated=output_truncated,
                        reasoning=combined_thinking,
                        reasoning_only=reasoning_only,
                        attempts=attempts,
                    )

                logger.info(
                    f"Ollama call to {clean_model} - {latency_ms}ms, "
                    f"{prompt_tokens}+{response_tokens} tokens (num_ctx={self.num_ctx})"
                )
                return GenerationResult(
                    text=cleaned_text,
                    model_version=resolved_version,
                    prompt_tokens=prompt_tokens,
                    response_tokens=response_tokens,
                    latency_ms=latency_ms,
                    cost_usd=0.0,
                    num_ctx=self.num_ctx,
                    truncated_input=truncated_input,
                    done_reason=done_reason,
                    output_truncated=output_truncated,
                    reasoning=combined_thinking,
                    reasoning_only=False,
                    attempts=attempts,
                )
            except Exception as e:
                last_error = e
                wait_time = max(0.05, self.base_backoff * (2 ** attempt)) if attempt + 1 < self.max_retries else 0.0
                logger.warning(
                    f"Ollama transient error, waiting {wait_time}s (attempt {attempts}/{self.max_retries}): {e}"
                )
                if wait_time > 0:
                    time.sleep(wait_time)

        error_msg = str(last_error) if last_error else "Unknown Ollama error"
        logger.error(f"All retries failed for {self.model}: {error_msg}")
        return GenerationResult(
            text="",
            model_version=resolved_version,
            prompt_tokens=0,
            response_tokens=0,
            latency_ms=0,
            cost_usd=0.0,
            error=error_msg,
            num_ctx=self.num_ctx,
            attempts=self.max_retries,
        )

    def generate(self, prompt: str) -> GenerationResult:
        """Generate a single response using native Ollama API or LiteLLM."""
        _ensure_env_loaded()
        if self.is_ollama:
            return self._generate_ollama(prompt)

        litellm = _get_litellm()
        last_error: Exception | None = None
        attempts_used = 0

        for attempt in range(self.max_retries):
            attempts_used = attempt + 1
            try:
                start_time = time.time()

                extra_kwargs: dict[str, Any] = {}
                if self.api_base:
                    extra_kwargs["api_base"] = self.api_base
                if self.model.startswith("openrouter/") and os.environ.get("OPENROUTER_API_KEY"):
                    extra_kwargs["api_key"] = os.environ.get("OPENROUTER_API_KEY")

                # G3: Keep temperature strictly invariant across retries
                response = litellm.completion(
                    model=self.model,
                    messages=[{"role": "user", "content": prompt}],
                    temperature=self.temperature,
                    max_tokens=self.max_tokens,
                    top_p=self.top_p,
                    seed=self.seed if self.seed is not None else None,
                    **extra_kwargs,
                )

                latency_ms = int((time.time() - start_time) * 1000)
                choice = response.choices[0]
                msg = choice.message
                raw_content = getattr(msg, "content", None) or ""
                reasoning_content = getattr(msg, "reasoning_content", None) or ""
                cleaned_text, block_thinking = extract_thinking_and_answer(raw_content)
                combined_reasoning = "\n".join(t for t in (reasoning_content, block_thinking) if t)

                model_version = getattr(response, "model", None) or self.model
                prompt_tokens = response.usage.prompt_tokens if response.usage else 0
                response_tokens = response.usage.completion_tokens if response.usage else 0
                finish_reason = getattr(choice, "finish_reason", None)
                output_truncated = (finish_reason == "length") or (
                    self.max_tokens > 0 and response_tokens >= self.max_tokens
                )
                truncated_input = self.num_ctx > 0 and prompt_tokens >= self.num_ctx

                cost_usd = None
                if hasattr(response, "_hidden_params") and "response_cost" in response._hidden_params:
                    cost_usd = response._hidden_params["response_cost"]
                elif hasattr(response, "cost"):
                    cost_usd = response.cost

                # G4: Do not fall back to reasoning_content when content is empty
                if not cleaned_text:
                    reasoning_only = bool(combined_reasoning)
                    err = (
                        "Empty final content (reasoning_only)"
                        if reasoning_only
                        else "Empty completion from model"
                    )
                    return GenerationResult(
                        text="",
                        model_version=model_version,
                        prompt_tokens=prompt_tokens,
                        response_tokens=response_tokens,
                        latency_ms=latency_ms,
                        cost_usd=cost_usd,
                        error=err,
                        num_ctx=self.num_ctx,
                        truncated_input=truncated_input,
                        done_reason=finish_reason,
                        output_truncated=output_truncated,
                        reasoning=combined_reasoning,
                        reasoning_only=reasoning_only,
                        attempts=attempts_used,
                    )

                logger.info(
                    f"API call to {self.model} - {latency_ms}ms, "
                    f"{prompt_tokens}+{response_tokens} tokens, cost=${cost_usd}"
                )

                return GenerationResult(
                    text=cleaned_text,
                    model_version=model_version,
                    prompt_tokens=prompt_tokens,
                    response_tokens=response_tokens,
                    latency_ms=latency_ms,
                    cost_usd=cost_usd,
                    num_ctx=self.num_ctx,
                    truncated_input=truncated_input,
                    done_reason=finish_reason,
                    output_truncated=output_truncated,
                    reasoning=combined_reasoning,
                    reasoning_only=False,
                    attempts=attempts_used,
                )

            except (
                getattr(litellm, "RateLimitError", Exception),
                getattr(litellm, "Timeout", Exception),
                getattr(litellm, "APIConnectionError", Exception),
                getattr(litellm, "ServiceUnavailableError", Exception),
                getattr(litellm, "InternalServerError", Exception),
            ) as e:
                last_error = e
                wait_time = max(1.0, self.base_backoff * (2 ** attempt))
                logger.warning(
                    f"Transient error ({type(e).__name__}), waiting {wait_time}s "
                    f"(attempt {attempts_used}/{self.max_retries}): {e}"
                )
                time.sleep(wait_time)

            except Exception as e:
                err_str = str(e).lower()
                if any(x in err_str for x in ["429", "503", "rate-limit", "rate limit", "overloaded", "temporarily"]):
                    last_error = e
                    wait_time = self.base_backoff * (2 ** attempt)
                    logger.warning(
                        f"Upstream rate/capacity limit, waiting {wait_time}s "
                        f"(attempt {attempts_used}/{self.max_retries}): {e}"
                    )
                    time.sleep(wait_time)
                else:
                    last_error = e
                    logger.error(f"Unexpected error for {self.model}: {e}")
                    break

        error_msg = str(last_error) if last_error else "Unknown error"
        logger.error(f"All retries failed for {self.model}: {error_msg}")

        return GenerationResult(
            text="",
            model_version=self.model,
            prompt_tokens=0,
            response_tokens=0,
            latency_ms=0,
            cost_usd=0.0,
            error=error_msg,
            num_ctx=self.num_ctx,
            attempts=attempts_used or self.max_retries,
        )

    def generate_batch(self, prompts: list[str]) -> list[GenerationResult]:
        return [self.generate(p) for p in prompts]

    def unload(self) -> None:
        """Unload model from Ollama memory if applicable."""
        clean_model = self.model.replace("ollama/", "", 1)
        if self.is_ollama or "ollama" in self.model:
            try:
                api_base = self.api_base or os.environ.get("OLLAMA_API_BASE", "http://localhost:11434")
                payload = json.dumps({"model": clean_model, "keep_alive": 0}).encode("utf-8")
                req = urllib.request.Request(
                    f"{api_base}/api/generate",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=5) as _:
                    pass
                logger.info(f"Unloaded {clean_model} from Ollama memory.")
            except Exception as exc:
                logger.warning(f"Could not unload {clean_model}: {exc}")
