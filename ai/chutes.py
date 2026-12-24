from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import aiohttp

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=180)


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
        response_format_json: bool = False,
    ) -> str:
        if not self._api_key:
            raise ChutesError("CHUTES_API_KEY is not configured")
        target_model = model or self._default_model
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        payload: dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if response_format_json:
            payload["response_format"] = {"type": "json_object"}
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
                    return data["choices"][0]["message"]["content"]
        except (asyncio.TimeoutError, aiohttp.ClientError) as exc:
            raise ChutesError(f"chutes transport failure: {exc}") from exc

    async def complete_json(
        self,
        system: str,
        user: str,
        *,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 2048,
    ) -> dict[str, Any]:
        raw = await self.complete(
            system,
            user,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format_json=True,
        )
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ChutesError(f"chutes returned non-json: {raw[:400]}") from exc
