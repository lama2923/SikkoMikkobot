from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import aiohttp

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=180)

_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)


class ChutesError(RuntimeError):
    pass


class ChutesClient:
    def __init__(self, api_key: str, base_url: str, default_model: str):
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._default_model = default_model

    @property
    def available(self) -> bool:
        return bool(self._api_key)

    async def complete(
        self,
        system: str,
        user: str,
        *,
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int = 4096,
    ) -> str:
        if not self._api_key:
            raise ChutesError("CHUTES_API_KEY is not configured")
        target_model = model or self._default_model
        payload = {
            "model": target_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self._base_url}/chat/completions"
        try:
            async with aiohttp.ClientSession(timeout=DEFAULT_TIMEOUT) as session:
                async with session.post(url, json=payload, headers=headers) as response:
                    text = await response.text()
                    if response.status >= 400:
                        raise ChutesError(f"chutes {response.status}: {text[:400]}")
                    data = json.loads(text)
        except (asyncio.TimeoutError, aiohttp.ClientError) as exc:
            raise ChutesError(f"chutes transport failure: {exc}") from exc
        message = data["choices"][0]["message"]
        content = message.get("content") or ""
        reasoning = message.get("reasoning_content") or ""
        return content if content.strip() else reasoning

    async def complete_json(
        self,
        system: str,
        user: str,
        *,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 4096,
    ) -> dict[str, Any]:
        raw = await self.complete(
            system,
            user,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        parsed = self._extract_json(raw)
        if parsed is None:
            raise ChutesError(f"chutes returned unparsable output: {raw[:400]}")
        return parsed

    @staticmethod
    def _extract_json(raw: str) -> dict[str, Any] | None:
        raw = raw.strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```(?:json)?\s*", "", raw)
            raw = re.sub(r"\s*```$", "", raw)
        try:
            candidate = json.loads(raw)
            if isinstance(candidate, dict):
                return candidate
        except json.JSONDecodeError:
            pass
        match = _JSON_BLOCK.search(raw)
        if match:
            try:
                candidate = json.loads(match.group(0))
                if isinstance(candidate, dict):
                    return candidate
            except json.JSONDecodeError:
                return None
        return None
