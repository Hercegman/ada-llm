"""Streaming chat client for the model gateway (OpenAI-compatible chat completions).

The application never talks to a model provider directly. Every call goes through
the gateway, so local and hosted models look the same and can be swapped by name.
"""

import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import httpx2 as httpx

from ada_llm.chat.budget import Usage

# content is a string, or a list of parts (text and images) for vision models
Message = dict[str, Any]


class LLMError(Exception):
    """The gateway or the model behind it failed."""


@dataclass
class Delta:
    text: str = ""
    usage: Usage | None = None


class ChatModel(Protocol):
    def stream(
        self, messages: Sequence[Message], *, model: str, max_tokens: int
    ) -> AsyncIterator[Delta]: ...


class GatewayModel:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout_s: float = 120.0,
        temperature: float = 0.1,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = base_url.rstrip("/") + "/v1/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._timeout = httpx.Timeout(timeout_s, connect=5.0)
        self._temperature = temperature
        self._transport = transport

    async def stream(
        self, messages: Sequence[Message], *, model: str, max_tokens: int
    ) -> AsyncIterator[Delta]:
        payload = {
            "model": model,
            "messages": list(messages),
            "max_tokens": max_tokens,
            "temperature": self._temperature,
            "stream": True,
            # Ask for a final chunk that carries the real token counts.
            "stream_options": {"include_usage": True},
        }
        try:
            async with (
                httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client,
                # Leaving this block closes the connection. When the caller stops
                # reading, for example on client disconnect, the model stops generating.
                client.stream("POST", self._url, json=payload, headers=self._headers) as response,
            ):
                if response.status_code != 200:
                    body = (await response.aread()).decode("utf-8", "replace")[:300]
                    raise LLMError(f"gateway returned {response.status_code}: {body}")
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    if chunk.get("error"):
                        raise LLMError(str(chunk["error"])[:300])
                    usage = chunk.get("usage")
                    if usage:
                        yield Delta(
                            usage=Usage(
                                int(usage.get("prompt_tokens", 0)),
                                int(usage.get("completion_tokens", 0)),
                                estimated=False,
                            )
                        )
                    for choice in chunk.get("choices") or []:
                        text = (choice.get("delta") or {}).get("content")
                        if text:
                            yield Delta(text=text)
        except httpx.HTTPError as exc:
            raise LLMError(f"gateway not reachable: {type(exc).__name__}") from exc
        except json.JSONDecodeError as exc:
            raise LLMError("gateway sent a malformed stream chunk") from exc
