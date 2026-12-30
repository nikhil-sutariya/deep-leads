"""
Shared AI access for all lead agents.

- `search()`     web-grounded research, via the configured provider
- `structured()` schema-constrained extraction, always via Gemini

Failures raise `AIProviderError` so callers can tell "the search broke" apart
from "the search found nothing".
"""
import asyncio
import time
from typing import Optional, Type, TypeVar

import httpx
from google import genai
from google.genai import types
from google.genai.errors import APIError
from loguru import logger
from pydantic import BaseModel

from app.core.config import get_settings

T = TypeVar("T", bound=BaseModel)

_RETRYABLE = {429, 500, 502, 503, 504}
_TIMEOUT_SECONDS = 120


class AIProviderError(RuntimeError):
    """The AI provider could not be reached or returned nothing usable."""


class AIClient:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.provider = self.settings.ai_provider.lower()
        if self.provider not in ("gemini", "perplexity"):
            raise ValueError(f"Unsupported AI provider: {self.provider}")
        if self.provider == "perplexity" and not self.settings.perplexity_api_key:
            raise ValueError("Perplexity API key not configured")
        self.client = genai.Client(
            api_key=self.settings.google_api_key,
            http_options=types.HttpOptions(timeout=_TIMEOUT_SECONDS * 1000),
        )

    async def search(self, prompt: str) -> str:
        """Research the web and return the findings as text."""
        call = self._perplexity_search if self.provider == "perplexity" else self._gemini_search
        return await asyncio.to_thread(self._with_retries, call, prompt)

    async def structured(self, prompt: str, schema: Type[T], model: Optional[str] = None) -> T:
        """Return an instance of `schema` filled in from the prompt."""
        return await asyncio.to_thread(
            self._with_retries, self._gemini_structured, prompt, schema,
            model or self.settings.gemini_fast_model,
        )

    def _with_retries(self, func, *args):
        attempts = max(1, self.settings.max_retries)
        for attempt in range(1, attempts + 1):
            try:
                return func(*args)
            except (APIError, httpx.HTTPError, AIProviderError) as exc:
                code = getattr(exc, "code", None)
                if isinstance(exc, httpx.HTTPStatusError):
                    code = exc.response.status_code
                if attempt == attempts or (code is not None and code not in _RETRYABLE):
                    raise AIProviderError(f"{type(exc).__name__}: {exc}") from exc
                logger.warning(f"AI call failed (attempt {attempt}/{attempts}): {exc}")
                time.sleep(2 ** attempt)

    def _gemini_search(self, prompt: str) -> str:
        response = self.client.models.generate_content(
            model=self.settings.gemini_search_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())]
            ),
        )
        if not response.text:
            raise AIProviderError("Search returned no text")
        metadata = response.candidates[0].grounding_metadata if response.candidates else None
        sources = {c.web.title for c in (metadata and metadata.grounding_chunks) or [] if c.web and c.web.title}
        suffix = f"\n\nSITES CONSULTED: {', '.join(sorted(sources))}" if sources else ""
        return response.text + suffix

    def _perplexity_search(self, prompt: str) -> str:
        with httpx.Client(timeout=_TIMEOUT_SECONDS) as client:
            response = client.post(
                "https://api.perplexity.ai/chat/completions",
                headers={"Authorization": f"Bearer {self.settings.perplexity_api_key}"},
                json={
                    "model": "sonar",
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.2,
                    "max_tokens": 4096,
                },
            )
            response.raise_for_status()
            text = response.json()["choices"][0]["message"]["content"]
        if not text:
            raise AIProviderError("Search returned no text")
        return text

    def _gemini_structured(self, prompt: str, schema: Type[T], model: str) -> T:
        response = self.client.models.generate_content(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.0,
                response_mime_type="application/json",
                response_schema=schema,
            ),
        )
        if not isinstance(response.parsed, schema):
            raise AIProviderError(f"Response did not match {schema.__name__}")
        return response.parsed
