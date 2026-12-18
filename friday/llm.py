"""FRIDAY LLM Provider Wrapper

Provides a unified interface for multi-provider LLM access.
Ollama is primary (local-first), with fallback to OpenAI/OpenRouter.
"""
import time
import json
import urllib.request
import urllib.error
from typing import Optional, Dict, Any
from enum import Enum


class LLMProvider(Enum):
    """Supported LLM providers."""
    OLLAMA = "ollama"
    OPENAI = "openai"
    OPENROUTER = "openrouter"


class LLMError(Exception):
    """LLM provider error."""
    pass


class LLMResponse:
    """Standardized LLM response."""

    def __init__(self, text: str, provider: str, model: str,
                 tokens_in: Optional[int] = None, tokens_out: Optional[int] = None,
                 latency_ms: Optional[float] = None, success: bool = True,
                 error: Optional[str] = None):
        self.text = text
        self.provider = provider
        self.model = model
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out
        self.latency_ms = latency_ms
        self.success = success
        self.error = error

    def to_dict(self) -> Dict[str, Any]:
        return {
            "text": self.text,
            "provider": self.provider,
            "model": self.model,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "latency_ms": self.latency_ms,
            "success": self.success,
            "error": self.error,
        }


class LLM:
    """Multi-provider LLM wrapper.

    Attributes:
        config: FRIDAY Config object.
    """

    def __init__(self, config):
        """Initialize LLM wrapper.

        Args:
            config: Config object.
        """
        self.config = config
        self._providers = {
            LLMProvider.OLLAMA: self._call_ollama,
            LLMProvider.OPENAI: self._call_openai_compatible,
            LLMProvider.OPENROUTER: self._call_openai_compatible,
        }

    def chat(self, prompt: str, model: Optional[str] = None) -> LLMResponse:
        """Chat conversationally with the LLM without task planning.

        Args:
            prompt: The chat prompt/reply.
            model: Optional model name override.

        Returns:
            LLMResponse with the conversation text.
        """
        # Use conversational prompt instead of IR compilation
        return self._call_provider(
            self._resolve_provider(None),
            prompt,
            model,
            chat_mode=True
        )

    def _call_provider(self, provider: LLMProvider, prompt: str,
                       model: Optional[str] = None, chat_mode: bool = False) -> LLMResponse:
        """Call a provider with the given prompt."""
        providers_to_try = [provider] if chat_mode else [provider] + self._fallback_order(provider)

        last_error = None
        for prov in providers_to_try:
            try:
                fn = self._providers[prov]
                prov_config = self._get_provider_config(prov)
                result = fn(prompt, prov_config.get("model", model), prov_config, chat_mode=chat_mode)
                if result.success:
                    return result
                last_error = result.error
            except Exception as e:
                last_error = str(e)
                continue

        return LLMResponse(
            text="",
            provider="none",
            model="",
            success=False,
            error=f"All providers failed. Last error: {last_error}",
        )

    def compile_prompt(self, raw: str, provider: Optional[str] = None,
                       model: Optional[str] = None) -> LLMResponse:
        """Compile a raw prompt into structured IR.

        Args:
            raw: Raw user prompt.
            provider: Optional provider name (ollama/openai/openrouter).
            model: Optional model name.

        Returns:
            LLMResponse with compiled IR in .text (JSON).
        """
        # Try primary provider first (Ollama), fall back if configured
        preferred = self._resolve_provider(provider)
        providers_to_try = [preferred] + self._fallback_order(preferred)

        last_error = None
        for prov in providers_to_try:
            try:
                fn = self._providers[prov]
                # Get provider-specific config
                prov_config = self._get_provider_config(prov)
                result = fn(raw, prov_config.get("model", model), prov_config)
                if result.success:
                    return result
                last_error = result.error
            except Exception as e:
                last_error = str(e)
                continue

        return LLMResponse(
            text="",
            provider="none",
            model="",
            success=False,
            error=f"All providers failed. Last error: {last_error}",
        )

    def _resolve_provider(self, requested: Optional[str] = None) -> LLMProvider:
        """Resolve which provider to use."""
        if requested:
            try:
                return LLMProvider(requested.lower())
            except ValueError:
                pass
        # Default to Ollama (local-first)
        return LLMProvider.OLLAMA

    def _fallback_order(self, primary: LLMProvider) -> list:
        """Get fallback provider order."""
        providers = [LLMProvider.OLLAMA, LLMProvider.OPENAI, LLMProvider.OPENROUTER]
        providers.remove(primary)
        # Only include providers that have config/credentials if non-local
        return [p for p in providers if self._has_config(p)]

    def _has_config(self, provider: LLMProvider) -> bool:
        """Check if provider has configuration/credentials."""
        config = self._get_provider_config(provider)
        if provider == LLMProvider.OLLAMA:
            return True  # Always available locally
        # For cloud providers, require API key
        return bool(config.get("api_key"))

    def _get_provider_config(self, provider: LLMProvider) -> Dict[str, Any]:
        """Get configuration for a specific provider."""
        providers = self.config.get_providers()

        if provider == LLMProvider.OLLAMA:
            return self.config.get_ollama_config()

        prov_data = providers.get(provider.value, {})
        return prov_data

    def _call_ollama(self, prompt: str, model: str, config: Dict[str, Any], chat_mode: bool = False) -> LLMResponse:
        """Call Ollama local model."""
        endpoint = config.get("endpoint", "http://localhost:11434")
        model = config.get("model", model)
        timeout = config.get("timeout", 30)

        url = f"{endpoint}/api/generate"

        if chat_mode:
            system_prompt = self._build_chat_prompt()
            payload = {
                "model": model,
                "prompt": f"{system_prompt}\n\nUser: {prompt}\n\nAssistant:",
                "stream": False,
            }
        else:
            payload = {
                "model": model,
                "prompt": self._build_system_prompt(prompt),
                "stream": False,
                "format": "json",
            }

        try:
            start = time.time()
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                latency_ms = (time.time() - start) * 1000

            text = data.get("response", "")
            tokens_out = data.get("eval_count", 0)
            tokens_in = data.get("prompt_eval_count", 0)

            return LLMResponse(
                text=text,
                provider="ollama",
                model=model,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                latency_ms=latency_ms,
            )

        except urllib.error.URLError as e:
            return LLMResponse(
                text="",
                provider="ollama",
                model=model,
                success=False,
                error=f"Ollama unreachable: {e}",
            )
        except Exception as e:
            return LLMResponse(
                text="",
                provider="ollama",
                model=model,
                success=False,
                error=f"Ollama error: {e}",
            )

    def _call_openai_compatible(self, prompt: str, model: str,
                                 config: Dict[str, Any], chat_mode: bool = False) -> LLMResponse:
        """Call OpenAI-compatible API (OpenAI or OpenRouter)."""
        endpoint = config.get("endpoint")
        api_key = config.get("api_key")
        model = config.get("model", model)

        if not endpoint or not api_key:
            return LLMResponse(
                text="",
                provider="openai-compatible",
                model=model,
                success=False,
                error="Missing endpoint or API key",
            )

        url = f"{endpoint}/chat/completions"

        if chat_mode:
            system_prompt = self._build_chat_prompt()
            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
                "stream": False,
            }
        else:
            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": self._build_system_prompt(prompt)},
                ],
                "stream": False,
                "response_format": {"type": "json_object"},
            }

        try:
            start = time.time()
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                latency_ms = (time.time() - start) * 1000

            text = data["choices"][0]["message"]["content"]
            usage = data.get("usage", {})
            tokens_in = usage.get("prompt_tokens", 0)
            tokens_out = usage.get("completion_tokens", 0)

            return LLMResponse(
                text=text,
                provider="openai-compatible",
                model=model,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                latency_ms=latency_ms,
            )

        except Exception as e:
            return LLMResponse(
                text="",
                provider="openai-compatible",
                model=model,
                success=False,
                error=f"OpenAI-compatible error: {e}",
            )

    def _build_system_prompt(self, raw_prompt: str) -> str:
        """Build the system prompt for compilation."""
        return f"""You are FRIDAY, a local AI assistant that compiles user prompts into structured execution plans (IR - Intermediate Representation).

Convert this user request into a JSON IR with these fields:
- goal: string (what the user wants to accomplish)
- scope: array of strings (what's included, what's excluded)
- constraints: array of strings (rules, limitations, safety requirements)
- verification: array of strings (how to verify success)
- context: array of strings (relevant facts, assumptions, environment details)
- inferred: array of strings (things you inferred but didn't explicitly state)

Respond with ONLY valid JSON. No markdown, no explanation.

User request: {raw_prompt}"""

    def _build_chat_prompt(self) -> str:
        """Build the conversational system prompt for chat mode."""
        return """You are FRIDAY, a friendly and capable AI assistant. You talk naturally and conversationally. You are not a task planner — just reply helpfully and casually. Keep responses concise unless asked for more detail."""