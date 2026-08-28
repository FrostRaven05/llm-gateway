from __future__ import annotations

from collections.abc import AsyncIterator

import httpx

from app.adapters.base import iter_sse_json, raise_for_provider, transport_error
from app.errors import GatewayError
from app.models import ModelRequest, ModelResult, ProviderEvent, Usage


class AnthropicMessagesAdapter:
    provider = "anthropic_messages"

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 60,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.client = client or httpx.AsyncClient(timeout=timeout)

    async def complete(self, request: ModelRequest) -> ModelResult:
        try:
            response = await self.client.post(
                f"{self.base_url}/v1/messages",
                headers=self._headers(),
                json=self._body(request, stream=False),
            )
        except httpx.TransportError as exc:
            raise transport_error(exc) from exc
        raise_for_provider(response)
        data = response.json()
        return ModelResult(
            text="".join(block.get("text", "") for block in data.get("content", []) if block.get("type") == "text"),
            provider_model=data.get("model", request.provider_model),
            provider_request_id=data.get("id") or response.headers.get("request-id"),
            usage=self._usage(data.get("usage") or {}),
            finish_reason=data.get("stop_reason") or "stop",
        )

    async def stream(self, request: ModelRequest) -> AsyncIterator[ProviderEvent]:
        input_tokens = 0
        cached_tokens = 0
        output_tokens = 0
        reasoning_tokens = 0
        try:
            async with self.client.stream(
                "POST",
                f"{self.base_url}/v1/messages",
                headers=self._headers(),
                json=self._body(request, stream=True),
            ) as response:
                raise_for_provider(response)
                async for event in iter_sse_json(response):
                    event_type = event.get("type")
                    if event_type == "message_start":
                        usage = (event.get("message") or {}).get("usage") or {}
                        input_tokens = usage.get("input_tokens", 0)
                        cached_tokens = usage.get("cache_read_input_tokens", 0)
                    elif event_type == "content_block_delta":
                        delta = event.get("delta") or {}
                        if delta.get("type") == "text_delta":
                            yield ProviderEvent(type="content.delta", delta=delta.get("text", ""))
                    elif event_type == "message_delta":
                        usage = event.get("usage") or {}
                        output_tokens = usage.get("output_tokens", output_tokens)
                        reasoning_tokens = (usage.get("output_tokens_details") or {}).get("thinking_tokens", 0)
                    elif event_type == "message_stop":
                        yield ProviderEvent(
                            type="usage.updated",
                            usage=Usage(
                                input_tokens=input_tokens,
                                output_tokens=output_tokens,
                                cached_tokens=cached_tokens,
                                reasoning_tokens=reasoning_tokens,
                            ),
                        )
                        yield ProviderEvent(type="response.completed")
                    elif event_type == "error":
                        error = event.get("error") or {}
                        raise GatewayError(
                            "upstream_stream_failed",
                            error.get("message", "provider stream failed"),
                            status_code=502,
                            retryable=True,
                        )
        except httpx.TransportError as exc:
            raise transport_error(exc) from exc

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

    @staticmethod
    def _body(request: ModelRequest, *, stream: bool) -> dict:
        systems = [message.content for message in request.messages if message.role == "system"]
        messages = []
        for message in request.messages:
            if message.role in ("user", "assistant"):
                messages.append({"role": message.role, "content": message.content})
            elif message.role == "tool":
                messages.append(
                    {
                        "role": "user",
                        "content": f"Tool result from {message.name or 'tool'}: {message.content}",
                    }
                )
        body = {
            "model": request.provider_model,
            "max_tokens": request.max_tokens,
            "messages": messages,
            "stream": stream,
        }
        if systems:
            body["system"] = "\n\n".join(systems)
        if request.response_format and request.response_format.get("type") == "json_schema":
            body["output_config"] = {
                "format": {
                    "type": "json_schema",
                    "schema": request.response_format["json_schema"]["schema"],
                }
            }
        return body

    @staticmethod
    def _usage(raw: dict) -> Usage:
        return Usage(
            input_tokens=raw.get("input_tokens", 0),
            output_tokens=raw.get("output_tokens", 0),
            cached_tokens=raw.get("cache_read_input_tokens", 0),
            reasoning_tokens=(raw.get("output_tokens_details") or {}).get("thinking_tokens", 0),
        )
