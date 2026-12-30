"""ScaleMax (scalemax.pro): one key for Claude, GPT, Gemini, Grok and more, through its OpenAI-compatible API."""

from __future__ import annotations

import re

import httpx

from .base import LLMError, LLMResponse, Message, ToolSpec
from .openai_provider import OpenAICompatibleProvider

# A key works at one of these only: prepaid credit, or a token pack.
BASES = ("https://api.scalemax.pro/v1", "https://api.scalemax.pro/token/v1")
PREFERRED = ("claude-opus-", "claude-sonnet-", "fable-", "gpt-")


def newest(models: list[dict]) -> str:
    """The newest model of the best family this key can use with tools."""
    ids = [m["id"] for m in models if (m.get("capabilities") or {}).get("chat_completions") and m["capabilities"].get("tools")]

    def version(model: str) -> tuple[int, ...]:
        return tuple(int(n) for n in re.findall(r"\d+", model.partition("[")[0]))

    for family in PREFERRED:
        if found := [i for i in ids if i.startswith(family)]:
            return max(found, key=version)
    if not ids:
        raise LLMError("This ScaleMax key has no chat models that can use tools.")
    return ids[0]


class ScaleMaxProvider:
    name = "scalemax"

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key
        self._api: OpenAICompatibleProvider | None = None
        self._base = ""
        self._model = ""

    async def _get(self, base: str, path: str) -> httpx.Response:
        async with httpx.AsyncClient(timeout=20) as client:
            return await client.get(f"{base}/{path}", headers={"Authorization": f"Bearer {self.api_key}"})

    async def _connect(self) -> OpenAICompatibleProvider:
        if self._api is None:
            for base in BASES:
                response = await self._get(base, "usage")
                if response.is_success:
                    self._base, self._api = base, OpenAICompatibleProvider("scalemax", self.api_key, base_url=base)
                    return self._api
                if response.status_code not in (401, 403, 404):
                    raise LLMError(f"ScaleMax answered {response.status_code}. Try again in a minute.")
            raise LLMError("ScaleMax did not accept this key. Copy it again from dashboard.scalemax.pro.")
        return self._api

    async def connection(self, model: str = "") -> tuple[str, str]:
        """Where this key works, and the model to use there."""
        await self._connect()
        if not (model or self._model):
            response = await self._get(self._base, "models")
            response.raise_for_status()
            self._model = newest(response.json()["data"])
        return self._base, model or self._model

    async def complete(self, model: str, system: str, messages: list[Message], tools: list[ToolSpec]) -> LLMResponse:
        api = await self._connect()
        _, model = await self.connection(model)
        return await api.complete(model, system, messages, tools)
