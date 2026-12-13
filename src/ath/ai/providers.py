from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import httpx


class LLMProviderError(RuntimeError):
    pass


class LLMProvider:
    """Minimal provider interface."""

    name: str = "base"

    def generate(self, prompt: str, *, system: Optional[str] = None, temperature: float = 0.2) -> str:
        raise NotImplementedError

    def is_available(self) -> bool:
        return True


class NullProvider(LLMProvider):
    """No LLM configured. Forces deterministic-only mode."""

    name = "null"

    def generate(self, prompt: str, *, system: Optional[str] = None, temperature: float = 0.2) -> str:
        raise LLMProviderError(
            "No LLM provider configured. Use MockProvider/OpenAICompatibleProvider or run in deterministic mode."
        )

    def is_available(self) -> bool:
        return False


class MockProvider(LLMProvider):
    """Deterministic mock provider for demos/tests.

    It does NOT call an external model. It returns a structured, grounded summary
    based on markers in the prompt. Useful for CI/demo and as a safe fallback.
    """

    name = "mock"

    def generate(self, prompt: str, *, system: Optional[str] = None, temperature: float = 0.2) -> str:
        # Extract key sections the copilot includes in prompts.
        lines = []
        lines.append("## AI Summary (mock provider - deterministic placeholder)")
        lines.append("")
        lines.append("This is a mock LLM response. Configure OpenAICompatibleProvider for real model output.")
        lines.append("")

        # Pull out a few grounded hints
        for marker in ("Flow:", "Status:", "Failed step:", "Root-cause category:", "Breaking changes:", "Missing operations:"):
            for line in prompt.splitlines():
                if line.strip().startswith(marker):
                    lines.append(f"- {line.strip()}")
        if len(lines) <= 5:
            lines.append("- Review the grounded evidence and deterministic analysis above.")
        lines.append("")
        lines.append("Recommended next action: confirm the evidence, fix the root cause, and re-run the flow/contract check.")
        return "\n".join(lines)


@dataclass
class OpenAICompatibleProvider(LLMProvider):
    """OpenAI-compatible chat completions provider.

    Works with OpenAI-style endpoints (OpenAI, Azure OpenAI compatible gateways,
    local vLLM/Ollama gateways that expose /v1/chat/completions, etc.).

    Configuration via args or env:
      ATH_LLM_BASE_URL   (e.g. https://api.openai.com/v1 or http://localhost:11434/v1)
      ATH_LLM_API_KEY    (optional for local endpoints)
      ATH_LLM_MODEL      (e.g. gpt-4o-mini, llama3.1)
    """

    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model: Optional[str] = None
    timeout_seconds: float = 30.0
    name: str = "openai_compatible"

    def __post_init__(self) -> None:
        self.base_url = (self.base_url or os.environ.get("ATH_LLM_BASE_URL") or "").rstrip("/") or None
        self.api_key = self.api_key or os.environ.get("ATH_LLM_API_KEY")
        self.model = self.model or os.environ.get("ATH_LLM_MODEL")

    def is_available(self) -> bool:
        return bool(self.base_url and self.model)

    def generate(self, prompt: str, *, system: Optional[str] = None, temperature: float = 0.2) -> str:
        if not self.base_url or not self.model:
            raise LLMProviderError(
                "OpenAICompatibleProvider not configured. Set ATH_LLM_BASE_URL and ATH_LLM_MODEL "
                "(and ATH_LLM_API_KEY if required)."
            )

        messages: List[Dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        url = self.base_url + "/chat/completions"
        try:
            resp = httpx.post(url, json=payload, headers=headers, timeout=self.timeout_seconds)
        except httpx.RequestError as e:
            raise LLMProviderError(f"LLM request failed: {e.__class__.__name__}") from e

        if resp.status_code >= 400:
            # Do not include response body (may echo prompt/data in some gateways).
            raise LLMProviderError(f"LLM endpoint returned HTTP {resp.status_code}")

        try:
            data = resp.json()
        except Exception as e:
            raise LLMProviderError("LLM endpoint returned non-JSON response") from e

        try:
            return data["choices"][0]["message"]["content"]
        except Exception as e:
            raise LLMProviderError("LLM response missing choices[0].message.content") from e


def provider_from_settings(settings: Optional[Dict[str, Any]] = None) -> LLMProvider:
    """Build an LLM provider from settings config (config/settings.yaml `llm` block).

    Safe: reads the API key from the environment variable named by `api_key_env`;
    the key itself is never stored in settings.
    """
    settings = settings or {}
    llm = settings.get("llm") or {}
    if not isinstance(llm, dict):
        llm = {}

    enabled = bool(llm.get("enabled", False))
    provider_name = str(llm.get("provider") or "none").strip().lower()

    if not enabled or provider_name in ("none", "null", "off", "disabled"):
        return NullProvider()
    if provider_name in ("mock", "test"):
        return MockProvider()

    if provider_name in ("openai_compatible", "openai-compatible", "openai"):
        api_key_env = str(llm.get("api_key_env") or "ATH_LLM_API_KEY")
        api_key = os.environ.get(api_key_env) or os.environ.get("ATH_LLM_API_KEY")
        base_url = llm.get("base_url") or os.environ.get("ATH_LLM_BASE_URL")
        model = llm.get("model") or os.environ.get("ATH_LLM_MODEL")
        timeout = float(llm.get("timeout_seconds") or 30)
        return OpenAICompatibleProvider(
            base_url=base_url,
            api_key=api_key,
            model=model,
            timeout_seconds=timeout,
        )

    # Unknown provider -> safe fallback
    return NullProvider()


def describe_llm_settings(settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return a safe summary of LLM config (no secret values)."""
    settings = settings or {}
    llm = settings.get("llm") or {}
    if not isinstance(llm, dict):
        llm = {}
    api_key_env = str(llm.get("api_key_env") or "ATH_LLM_API_KEY")
    api_key_set = bool(os.environ.get(api_key_env))
    provider_name = str(llm.get("provider") or "none").strip().lower()
    enabled = bool(llm.get("enabled", False))
    base_url = llm.get("base_url") or os.environ.get("ATH_LLM_BASE_URL") or ""
    model = llm.get("model") or os.environ.get("ATH_LLM_MODEL") or ""
    # compute availability without exposing key
    available = False
    reason = "disabled"
    if not enabled or provider_name in ("none", "null", "off", "disabled"):
        reason = "disabled (deterministic mode)"
    elif provider_name in ("mock", "test"):
        available = True
        reason = "mock provider (deterministic placeholder)"
    elif provider_name in ("openai_compatible", "openai-compatible", "openai"):
        if base_url and model:
            available = True
            reason = "configured" + (" (API key present)" if api_key_set else " (no API key env var set; may work for local endpoints)")
        else:
            reason = "missing base_url or model"
    else:
        reason = f"unknown provider: {provider_name}"

    return {
        "enabled": enabled,
        "provider": provider_name,
        "base_url": base_url,
        "model": model,
        "api_key_env": api_key_env,
        "api_key_present": api_key_set,
        "temperature": llm.get("temperature", 0.2),
        "timeout_seconds": llm.get("timeout_seconds", 30),
        "available": available,
        "status": reason,
    }
