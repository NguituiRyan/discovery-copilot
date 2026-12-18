"""Minimal client for free, OpenAI-compatible chat endpoints.

Discovery Copilot only runs on models that anyone can use for free:
open-weight models on Groq's free tier (default), Google AI Studio's free
Gemini tier, OpenRouter ":free" models, or a local Ollama model.

Configuration (environment variables):
    LLM_PROVIDER   groq | gemini | openrouter | ollama | mock   (default: groq)
    LLM_API_KEY    the provider's free API key (not needed for ollama/mock)
    LLM_MODEL      optional override of the provider's default model
    LLM_BASE_URL   optional override of the provider's endpoint
    LLM_FALLBACKS  optional comma list of backups tried in order when the main
                   model is rate-limited or down, e.g.
                   "openrouter:z-ai/glm-5.3:free,gemini".
                   Each backup reads its key from <PROVIDER>_API_KEY
                   (GROQ_API_KEY, GEMINI_API_KEY, OPENROUTER_API_KEY).

"mock" is a deterministic stand-in used ONLY by the automated tests. It does
not call any model and must never be used for a demo.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass

import httpx

PRESETS = {
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "model": "llama-3.3-70b-versatile",  # open-weight (Meta Llama 3.3), Groq free tier
    },
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash",  # Google AI Studio free tier (2.0 Flash was retired)
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "nvidia/nemotron-3-ultra-550b-a55b:free",  # open-weight NVIDIA Nemotron, OpenRouter free tier
    },
    "ollama": {
        "base_url": "http://localhost:11434/v1",
        "model": "llama3.1:8b",
    },
}


class LLMError(RuntimeError):
    """Raised when the model can't be reached or keeps returning bad output."""


@dataclass
class LLMConfig:
    provider: str
    base_url: str
    model: str
    api_key: str

    @classmethod
    def from_env(cls) -> "LLMConfig":
        provider = os.getenv("LLM_PROVIDER", "groq").strip().lower()
        preset = PRESETS.get(provider, {"base_url": "", "model": "mock"})
        return cls(
            provider=provider,
            base_url=os.getenv("LLM_BASE_URL", preset["base_url"]).rstrip("/"),
            model=os.getenv("LLM_MODEL", preset["model"]),
            api_key=os.getenv("LLM_API_KEY", "") or os.getenv(f"{provider.upper()}_API_KEY", ""),
        )

    @classmethod
    def fallbacks_from_env(cls) -> list["LLMConfig"]:
        """Backup models from LLM_FALLBACKS ("provider" or "provider:model", comma separated)."""
        out = []
        for item in os.getenv("LLM_FALLBACKS", "").split(","):
            item = item.strip()
            if not item:
                continue
            provider, _, model = item.partition(":")
            provider = provider.strip().lower()
            preset = PRESETS.get(provider)
            if not preset:
                continue
            key = os.getenv(f"{provider.upper()}_API_KEY", "")
            if provider != "ollama" and not key:
                continue
            out.append(cls(provider=provider, base_url=preset["base_url"],
                           model=model.strip() or preset["model"], api_key=key))
        return out

    def public_info(self) -> dict:
        """What the UI shows about the model in use (never the key)."""
        return {"provider": self.provider, "model": self.model}


class LLMClient:
    """Calls the model and returns parsed JSON, with retries.

    Every call is counted so the app can report calls and tokens per run,
    which the AI Disclosure Statement asks for.
    """

    def __init__(self, config: LLMConfig | None = None, mock=None,
                 fallbacks: list[LLMConfig] | None = None):
        self.config = config or LLMConfig.from_env()
        self.fallbacks = fallbacks if fallbacks is not None else (
            [] if config is not None else LLMConfig.fallbacks_from_env())
        self.mock = mock
        self.calls = 0
        self.tokens = 0
        self.used: list[dict] = []  # every model that actually answered, for the disclosure meter
        self._lock = threading.Lock()  # interviews are read in parallel

    def models_used(self) -> list[dict]:
        return self.used or [self.config.public_info()]

    def chat_json(self, system: str, user: str, *, temperature: float = 0.2,
                  max_retries: int = 2, task: str = "") -> dict:
        """Ask for a JSON object. Retries on network errors and invalid JSON."""
        if self.config.provider == "mock":
            if self.mock is None:
                raise LLMError("Mock provider selected but no mock function supplied.")
            self.calls += 1
            return self.mock(task, user)

        chain = [c for c in [self.config, *self.fallbacks]
                 if c.provider == "ollama" or c.api_key]
        if not chain:
            raise LLMError(
                f"No API key set for {self.config.provider}. Create a free key and set LLM_API_KEY."
            )

        errors = []
        for index, cfg in enumerate(chain):
            try:
                return self._chat_one(cfg, system, user, temperature, max_retries,
                                      last=index == len(chain) - 1)
            except LLMError as exc:
                errors.append(f"{cfg.provider}/{cfg.model}: {exc}")
        raise LLMError(" | ".join(errors)[:600])

    def _chat_one(self, cfg: LLMConfig, system: str, user: str, temperature: float,
                  max_retries: int, last: bool = True) -> dict:
        messages = [
            {"role": "system", "content": system + "\nRespond with one valid JSON object only."},
            {"role": "user", "content": user},
        ]
        last_error = ""
        for attempt in range(max_retries + 1):
            try:
                data = self._post(cfg, messages, temperature)
                usage = data.get("usage") or {}
                with self._lock:
                    self.calls += 1
                    self.tokens += int(usage.get("total_tokens") or 0)
                content = data["choices"][0]["message"]["content"]
                result = parse_json(content)
                info = cfg.public_info()
                with self._lock:
                    if info not in self.used:
                        self.used.append(info)
                return result
            except httpx.HTTPStatusError as exc:
                last_error = f"HTTP {exc.response.status_code}: {exc.response.text[:200]}"
                code = exc.response.status_code
                if code in (401, 403, 404):
                    break  # bad key or retired model: retrying won't help, try the next model
                if code == 429 and not last:
                    break  # rate-limited: move to the next free model now instead of waiting
                time.sleep(4 * (attempt + 1) if code == 429 else 1)  # free tiers rate-limit; back off
            except httpx.HTTPError as exc:
                last_error = str(exc) or exc.__class__.__name__
                time.sleep(1)
            except (KeyError, ValueError, IndexError, TypeError) as exc:
                last_error = str(exc)
                messages.append({
                    "role": "user",
                    "content": "Your last reply was not valid JSON for the schema. Reply again with valid JSON only.",
                })
        raise LLMError(f"failed after {attempt + 1} tries: {last_error[:300]}")

    def _post(self, cfg: LLMConfig, messages: list, temperature: float) -> dict:
        headers = {"Content-Type": "application/json"}
        if cfg.api_key:
            headers["Authorization"] = f"Bearer {cfg.api_key}"
        body = {
            "model": cfg.model,
            "messages": messages,
            "temperature": temperature,
            "response_format": {"type": "json_object"},
        }
        if cfg.provider == "openrouter":
            # Extraction needs no chain of thought: switching reasoning off makes a call
            # about 7x faster on reasoning models (40s -> 6s per interview on Nemotron).
            body["reasoning"] = {"enabled": False}
        with httpx.Client(timeout=120) as client:
            resp = client.post(f"{cfg.base_url}/chat/completions", headers=headers, json=body)
            if resp.status_code == 400 and "easoning" in resp.text and "reasoning" in body:
                body.pop("reasoning")  # some models make reasoning mandatory
                resp = client.post(f"{cfg.base_url}/chat/completions", headers=headers, json=body)
            if resp.status_code == 400 and "response_format" in resp.text:
                body.pop("response_format")  # some free endpoints don't support JSON mode
                resp = client.post(f"{cfg.base_url}/chat/completions", headers=headers, json=body)
            resp.raise_for_status()
            return resp.json()


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def parse_json(text: str) -> dict:
    """Parse a JSON object from model output, tolerating code fences and chatter."""
    cleaned = _FENCE.sub("", text.strip())
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("No JSON object in model output")
        value = json.loads(cleaned[start:end + 1])
    if not isinstance(value, dict):
        raise ValueError("Model output is not a JSON object")
    return value
