from __future__ import annotations

from collections.abc import AsyncIterator

import httpx

from app.adapters.base import iter_sse_json, raise_for_provider, transport_error
from app.errors import GatewayError
from app.models import ModelRequest, ModelResult, ProviderEvent, Usage


class OpenAIResponsesAdapter:
    provider = "openai_responses"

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
                f"{self.base_url}/v1/responses",
                headers=self._headers(),
                json=self._body(request, stream=False),
            )
        except httpx.TransportError as exc:
            raise transport_error(exc) from exc
        raise_for_provider(response)
        data = response.json()
        usage = self._usage(data.get("usage") or {})
        return ModelResult(
            text=self._text(data),
            provider_model=data.get("model", request.provider_model),
            provider_request_id=data.get("id") or response.headers.get("x-request-id"),
            usage=usage,
            finish_reason="stop" if data.get("status") in (None, "completed") else data.get("status"),
        )

    async def stream(self, request: ModelRequest) -> AsyncIterator[ProviderEvent]:
        try:
            async with self.client.stream(
                "POST",
                f"{self.base_url}/v1/responses",
                headers=self._headers(),
                json=self._body(request, stream=True),
            ) as response:
                raise_for_provider(response)
                async for event in iter_sse_json(response):
                    event_type = event.get("type")
                    if event_type == "response.output_text.delta":
                        yield ProviderEvent(type="content.delta", delta=event.get("delta", ""))
                    elif event_type == "response.completed":
                        usage = self._usage((event.get("response") or {}).get("usage") or {})
                        yield ProviderEvent(type="usage.updated", usage=usage)
                        yield ProviderEvent(type="response.completed")
                    elif event_type in ("response.failed", "error"):
                        error = event.get("error") or (event.get("response") or {}).get("error") or {}
                        raise GatewayError(
                            "upstream_stream_failed",
                            error.get("message", "provider stream failed"),
                            status_code=502,
                            retryable=True,
                        )
        except httpx.TransportError as exc:
            raise transport_error(exc) from exc

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    @staticmethod
    def _body(request: ModelRequest, *, stream: bool) -> dict:
        input_messages = []
        for message in request.messages:
            if message.role == "tool":
                input_messages.append(
                    {
                        "role": "user",
                        "content": f"Tool result from {message.name or 'tool'}: {message.content}",
                    }
                )
            else:
                input_messages.append({"role": message.role, "content": message.content})
        body = {
            "model": request.provider_model,
            "input": input_messages,
            "temperature": request.temperature,
            "max_output_tokens": request.max_tokens,
            "stream": stream,
            "store": False,
        }
        if request.response_format:
            if request.response_format.get("type") == "json_schema":
                body["text"] = {"format": {"type": "json_schema", **request.response_format["json_schema"]}}
            elif request.response_format.get("type") == "json_object":
                body["text"] = {"format": {"type": "json_object"}}
        return body

    @staticmethod
    def _text(data: dict) -> str:
        parts: list[str] = []
        for item in data.get("output", []):
            for content in item.get("content", []):
                if content.get("type") == "output_text":
                    parts.append(content.get("text", ""))
        return "".join(parts)

    @staticmethod
    def _usage(raw: dict) -> Usage:
        return Usage(
            input_tokens=raw.get("input_tokens", 0),
            output_tokens=raw.get("output_tokens", 0),
            cached_tokens=(raw.get("input_tokens_details") or {}).get("cached_tokens", 0),
            reasoning_tokens=(raw.get("output_tokens_details") or {}).get("reasoning_tokens", 0),
        )
